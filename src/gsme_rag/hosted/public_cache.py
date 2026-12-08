"""Short-lived PostgreSQL cache for verified public FAQ answers only."""

from datetime import datetime, timedelta, timezone
from psycopg.types.json import Jsonb


class PublicAnswerCache:
    def __init__(self, store, tenant, ttl_seconds=120, max_bytes=100_000):
        self.store, self.tenant = store, tenant
        self.ttl_seconds, self.max_bytes = ttl_seconds, max_bytes

    def get(self, key):
        with self.store.connect() as db:
            row = db.execute("""SELECT response FROM hosted_public_answer_cache
                WHERE tenant_id=%s AND cache_key=%s AND expires_at>now()""",
                (self.tenant, key)).fetchone()
        return row["response"] if row else None

    def put(self, key, value):
        import json
        # Never turn a transient abstention or provider problem into a shared
        # negative answer; only validated, cited answers are worth reusing.
        if value.get("status") != "answered" or not value.get("citations"):
            return
        if len(json.dumps(value, ensure_ascii=True).encode()) > self.max_bytes:
            return
        deadline = datetime.now(timezone.utc) + timedelta(seconds=self.ttl_seconds)
        with self.store.connect() as db:
            db.execute("""INSERT INTO hosted_public_answer_cache(tenant_id,cache_key,response,expires_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(tenant_id,cache_key) DO UPDATE
                SET response=excluded.response,expires_at=excluded.expires_at""",
                (self.tenant, key, Jsonb(value), deadline))
            db.execute("DELETE FROM hosted_public_answer_cache WHERE expires_at<=now()")


def all_public_faq_sources(store, tenant, report):
    """Never share a cached answer if even one retrieved passage is private."""
    from .history import source_keys

    keys, _ = source_keys(report)
    if not keys:
        return False
    with store.connect() as db:
        rows = db.execute("""SELECT DISTINCT c.version_id,c.source_chunk_id FROM approved_current_evidence c
            JOIN document_versions v ON v.id=c.version_id
            JOIN documents d ON d.id=v.document_id
            JOIN document_access a ON a.document_id=d.id
            JOIN unnest(%s::uuid[],%s::text[]) AS wanted(version_id,chunk_id)
              ON wanted.version_id=c.version_id AND wanted.chunk_id=c.source_chunk_id
            WHERE d.tenant_id=%s AND a.tenant_id=%s AND a.visibility='company_faq'
              AND a.public_version_id=v.id AND d.current_version_id=v.id""",
            ([v for v, _ in keys], [c for _, c in keys], tenant, tenant)).fetchall()
    return {(str(row["version_id"]), row["source_chunk_id"]) for row in rows} == keys
