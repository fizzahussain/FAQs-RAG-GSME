"""PostgreSQL owns versions reviews jobs and schedule rows"""

from datetime import date
from pathlib import Path
import json
import csv
from zipfile import BadZipFile
from lxml.etree import XMLSyntaxError
from openpyxl.utils.exceptions import InvalidFileException
import re
from uuid import UUID, uuid4, uuid5

import psycopg
from psycopg.rows import dict_row

from gsme_rag.chunking.chunker import CHUNKER_VERSION
from gsme_rag.models import MarkdownChunk
from gsme_rag.storage.files import checksum, save_original, verified_markdown
from gsme_rag.parsing.limits import validate_office_container
from gsme_rag.storage.acceptance import CLEAN_TEXT_POLICY, clean_text_eligible, chunk_warning_codes as _chunk_warning_codes
from gsme_rag.parsing.schedules import resolve_schedule_kind, is_schedule_header, parse_schedule_workbook
from gsme_rag.version import PARSER_VERSION
from gsme_rag.parsing.profile import source_profile
from gsme_rag.parsing.links import missing_link_reference
from gsme_rag.text import normalize_inline


POINT_NAMESPACE = UUID("09e8281a-b989-43ae-ac31-f6b6990f3a14")


def _page_warning_codes(parsed, chunk: MarkdownChunk) -> list[str]:
    """Attach page warnings only to their affected extraction unit when known.

    The raw warning manifest is retained unchanged. FAQ table gaps include the
    question text so an empty answer cell does not taint every row on its page.
    """
    codes = {"link_target_missing"} if missing_link_reference(chunk.text) else set()
    if chunk.source_page_start is None:
        return sorted(codes)
    last = chunk.source_page_end or chunk.source_page_start
    for warning in parsed.warnings:
        if warning.code == "link_target_missing":
            continue
        if warning.code == "text_fidelity_region_needs_review" and not chunk.review_required:
            continue
        match = re.match(r"page (\d+)(?:\b|;)", warning.location or "")
        if not match or not chunk.source_page_start <= int(match.group(1)) <= last:
            continue
        if warning.code == "missing_table_answer":
            question_match = re.search(r"; question:\s*(.+)$", warning.location or "")
            # New warnings are row-specific. Legacy warnings without a question
            # remain page-wide so an old ambiguous extraction fails closed.
            if question_match:
                warning_question = normalize_inline(question_match.group(1)).casefold()
                chunk_question = normalize_inline(chunk.faq_question or "").casefold()
                if not chunk_question or chunk_question != warning_question:
                    continue
        codes.add(warning.code)
    return sorted(codes)


def _review_warning_codes(text: str, stored_codes: list[str]) -> list[str]:
    """Correct old page-wide link labels for display, without rewriting history."""
    codes = set(stored_codes) - {"link_target_missing"}
    if missing_link_reference(text):
        codes.add("link_target_missing")
    return sorted(codes)


class EvidenceStore:
    def __init__(self, database_url: str):
        self.database_url = database_url

    def connect(self):
        return psycopg.connect(self.database_url, row_factory=dict_row, connect_timeout=10)

    def migrate(self) -> list[str]:
        applied = []
        # SQL travels with the package, so wheel installs can migrate too.
        directory = Path(__file__).with_name("migrations")
        migrations = sorted(directory.glob("[0-9][0-9][0-9]_*.sql"))
        if not migrations:
            raise ValueError("No SQL migrations found in the project folder")
        with self.connect() as db:
            db.execute("SELECT pg_advisory_xact_lock(644081525)")
            db.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
            )
            for path in migrations:
                if db.execute(
                    "SELECT 1 FROM schema_migrations WHERE name=%s", (path.name,)
                ).fetchone():
                    continue
                db.execute(path.read_text(encoding="utf-8"))
                db.execute("INSERT INTO schema_migrations(name) VALUES (%s)", (path.name,))
                applied.append(path.name)
        return applied

    @staticmethod
    def _same_source_version(db, document_id, digest: str, schedule_kind: str | None, profile: dict):
        # The digest belongs to a version and never becomes the document ID
        return db.execute(
            """SELECT id, state FROM document_versions
            WHERE document_id=%s AND source_sha256=%s AND parser_version=%s
              AND chunker_version=%s AND schedule_kind IS NOT DISTINCT FROM %s AND parse_options=%s::jsonb
            ORDER BY created_at DESC LIMIT 1""",
            (document_id, digest, PARSER_VERSION, CHUNKER_VERSION, schedule_kind, json.dumps(profile)),
        ).fetchone()

    def submit(
        self,
        tenant_id: str,
        source: Path,
        data_dir: Path,
        document_id: str | None = None,
        schedule_kind: str | None = None,
    ) -> dict:
        if not tenant_id.strip() or source.suffix.lower() not in {
            ".docx",
            ".pptx",
            ".xlsx",
            ".pdf",
            ".csv",
            ".png",
            ".jpg",
            ".jpeg",
            ".tif",
            ".tiff",
            ".bmp",
        }:
            raise ValueError("Tenant and a supported file are required")
        if schedule_kind not in (None, "full", "shared"):
            raise ValueError("schedule_kind must be full or shared")
        if not source.is_file() or source.is_symlink():
            raise ValueError("Source must be a regular local file")
        validate_office_container(source)
        is_schedule = False
        if source.suffix.lower() == ".csv":
            with source.open("r", encoding="utf-8-sig", newline="") as incoming:
                header = next((row for row in csv.reader(incoming, strict=True)
                               if any(value.strip() for value in row)), [])
            is_schedule = is_schedule_header(header)
        try:
            workbook_rows = parse_schedule_workbook(source, schedule_kind) if source.suffix.lower() == ".xlsx" else None
        except (BadZipFile, XMLSyntaxError, InvalidFileException, KeyError):
            raise ValueError("The XLSX file is invalid or unreadable") from None
        if workbook_rows is not None:
            is_schedule = True
            kinds = {row["schedule_kind"] for row in workbook_rows}
            schedule_kind = next(iter(kinds)) if len(kinds) == 1 else None
        elif is_schedule:
            schedule_kind = resolve_schedule_kind(source.name, schedule_kind)
            if not schedule_kind:
                raise ValueError("Schedule CSV needs Full or Shared selection")
        elif schedule_kind:
            raise ValueError("Full/Shared is only for recognized schedule CSV/XLSX files")
        logical_id = UUID(document_id) if document_id else uuid4()
        profile = source_profile(source)
        if document_id:
            # Check unchanged bytes before copying a large file again
            digest = checksum(source)
            with self.connect() as db:
                owned = db.execute(
                    "SELECT 1 FROM documents WHERE id=%s AND tenant_id=%s", (logical_id, tenant_id)
                ).fetchone()
                if not owned:
                    raise ValueError("Document does not belong to this tenant")
                previous = self._same_source_version(db, logical_id, digest, schedule_kind, profile)
                if previous and previous["state"] not in ("failed", "superseded"):
                    return {
                        "document_id": str(logical_id),
                        "version_id": str(previous["id"]),
                        "state": previous["state"],
                        "no_op": True,
                    }

        version_id = uuid4()
        saved, digest = save_original(source, data_dir, tenant_id, str(version_id))
        committed = False
        try:
            with self.connect() as db:
                if document_id:
                    existing = db.execute(
                        "SELECT id FROM documents WHERE id=%s AND tenant_id=%s FOR UPDATE",
                        (logical_id, tenant_id),
                    ).fetchone()
                    if not existing:
                        raise ValueError("Document does not belong to this tenant")
                else:
                    db.execute(
                        "INSERT INTO documents(id,tenant_id) VALUES (%s,%s)",
                        (logical_id, tenant_id),
                    )
                # Repeat the check under the document lock for concurrent submissions
                previous = self._same_source_version(db, logical_id, digest, schedule_kind, profile)
                if previous and previous["state"] not in ("failed", "superseded"):
                    return {
                        "document_id": str(logical_id),
                        "version_id": str(previous["id"]),
                        "state": previous["state"],
                        "no_op": True,
                    }
                db.execute(
                    """INSERT INTO document_versions
                    (id,document_id,parser_version,chunker_version,normalized_sha256,artifact_path,
                     state,source_sha256,source_file,original_path,document_class,schedule_kind,parse_options)
                    VALUES (%s,%s,%s,%s,%s,%s,'queued',%s,%s,%s,%s,%s,%s)""",
                    (
                        version_id,
                        logical_id,
                        PARSER_VERSION,
                        CHUNKER_VERSION,
                        "0" * 64,
                        "",
                        digest,
                        source.name,
                        str(saved),
                        "schedule" if is_schedule else "document",
                        schedule_kind,
                        json.dumps(profile),
                    ),
                )
                job_id = uuid4()
                db.execute(
                    """INSERT INTO ingestion_jobs(id,tenant_id,document_id,version_id,state)
                              VALUES (%s,%s,%s,%s,'queued')""",
                    (job_id, tenant_id, logical_id, version_id),
                )
            committed = True
            return {
                "document_id": str(logical_id),
                "version_id": str(version_id),
                "job_id": str(job_id),
                "state": "queued",
                "no_op": False,
            }
        finally:
            # A failed or duplicate submission has no version that owns this copy
            if not committed:
                saved.unlink(missing_ok=True)
                try:
                    saved.parent.rmdir()
                except OSError:
                    pass

    def job_status(self, tenant_id: str, job_id: str) -> dict | None:
        with self.connect() as db:
            row = db.execute(
                """SELECT id, document_id, version_id, state, attempts, last_error
                   FROM ingestion_jobs WHERE tenant_id=%s AND id=%s""",
                (tenant_id, job_id),
            ).fetchone()
            return (
                {k: str(v) if isinstance(v, UUID) else v for k, v in row.items()} if row else None
            )

    def inspect_version(self, tenant_id: str, version_id: str, limit: int = 50,
                        offset: int = 0, *, status: str | None = None,
                        page: int | None = None) -> dict | None:
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Inspection limit must be between 1 and 100; offset must be nonnegative")
        if status not in {None, "pending", "approved", "rejected", "excluded"} or (page is not None and not 1 <= page <= 2147483647):
            raise ValueError("Use a valid evidence status and positive source page")
        # Filters are applied before pagination, never to just the visible batch.
        filters = " AND (%s::text IS NULL OR c.evidence_status=%s) AND (%s::int IS NULL OR (c.source_page_start<=%s AND COALESCE(c.source_page_end,c.source_page_start)>=%s))"
        params = (status, status, page, page, page)
        with self.connect() as db:
            version = db.execute(
                """SELECT v.id,v.document_id,v.source_file,v.source_sha256,v.state,
                v.artifact_path,v.original_path,v.document_class,v.schedule_kind,
                v.parser_version,v.chunker_version,v.normalized_sha256,v.parse_options,
                COALESCE(d.current_version_id=v.id,false) AS is_current,
                (v.state NOT IN ('failed','superseded') AND NOT EXISTS (
                    SELECT 1 FROM document_versions newer
                    WHERE newer.document_id=v.document_id
                      AND newer.state NOT IN ('failed','superseded')
                      AND (newer.created_at>v.created_at OR
                           (newer.created_at=v.created_at AND newer.id>v.id))
                )) AS is_review_target
                FROM document_versions v JOIN documents d ON d.id=v.document_id
                WHERE d.tenant_id=%s AND v.id=%s""",
                (tenant_id, version_id),
            ).fetchone()
            if not version:
                return None
            chunks = db.execute(
                """SELECT c.source_chunk_id,c.evidence_text,c.source_page_start,
                c.source_page_end,c.source_anchor,c.warning_codes,c.parser_backend,
                c.category,c.chunk_type,c.review_required,c.evidence_status,c.heading_path,
                c.chunk_index,c.unit_id,c.part_index,c.part_count,c.faq_question,c.table_row_number,
                COALESCE((SELECT jsonb_agg(jsonb_build_object('model_version',j.model_version,
                  'collection',j.collection_name,'state',j.state,'last_error',j.last_error,
                  'retryable',j.retryable,'attempts',j.attempt_count,'next_attempt_at',j.next_attempt_at))
                  FROM index_jobs j WHERE j.chunk_id=c.id),'[]'::jsonb) AS index_jobs,
                r.decision AS latest_decision,r.source_verified,r.reviewer,r.approval_basis
                FROM evidence_chunks c LEFT JOIN LATERAL (
                    SELECT decision,source_verified,reviewer,approval_basis FROM review_decisions
                    WHERE chunk_id=c.id ORDER BY decision_order DESC LIMIT 1) r ON true
                WHERE c.version_id=%s""" + filters + " ORDER BY c.chunk_index NULLS LAST,c.created_at,c.id LIMIT %s OFFSET %s",
                (version_id, *params, limit, offset),
            ).fetchall()
            total = db.execute("SELECT count(*) AS count FROM evidence_chunks WHERE version_id=%s",
                               (version_id,)).fetchone()["count"]
            filtered = db.execute("SELECT count(*) AS count FROM evidence_chunks c WHERE c.version_id=%s" + filters,
                                  (version_id, *params)).fetchone()["count"]
            counts = db.execute("SELECT evidence_status,count(*) AS count FROM evidence_chunks WHERE version_id=%s GROUP BY evidence_status",
                                (version_id,)).fetchall()
            for chunk in chunks:
                chunk["raw_warning_codes"] = chunk["warning_codes"]
                chunk["warning_codes"] = _review_warning_codes(chunk["evidence_text"], chunk["raw_warning_codes"])
            return {"version": version, "chunks": chunks, "total_chunks": total,
                    "filtered_chunks": filtered, "status_counts": {row["evidence_status"]: row["count"] for row in counts},
                    "offset": offset, "next_offset": offset + limit if offset + limit < filtered else None,
                    "review_manifest_path": str(Path(version["artifact_path"]).with_name(
                        "review_manifest.json")) if version["artifact_path"] else None}

    def coverage_rows(self, tenant_id: str, version_id: str) -> list[dict]:
        """Aggregate the entire version, independently of the review UI's page."""
        with self.connect() as db:
            return db.execute("""SELECT c.source_page_start AS page_start,
                COALESCE(c.source_page_end,c.source_page_start) AS page_end,
                c.evidence_status,c.review_required,count(*) AS chunks,
                count(*) FILTER (WHERE r.decision='approved' AND r.source_verified) AS verified_chunks
                FROM evidence_chunks c JOIN document_versions v ON v.id=c.version_id
                JOIN documents d ON d.id=v.document_id LEFT JOIN LATERAL (
                    SELECT decision,source_verified FROM review_decisions WHERE chunk_id=c.id
                    ORDER BY decision_order DESC LIMIT 1) r ON true
                WHERE d.tenant_id=%s AND v.id=%s
                GROUP BY c.source_page_start,c.source_page_end,c.evidence_status,c.review_required""",
                (tenant_id, version_id)).fetchall()

    def list_versions(self, tenant_id: str, limit: int = 50) -> list[dict]:
        if not tenant_id.strip() or not 1 <= limit <= 100:
            raise ValueError("Tenant and bounded limit are required")
        with self.connect() as db:
            return db.execute(
                """SELECT v.id, v.document_id, v.source_file, v.source_sha256,
                   v.state, v.created_at, v.document_class,j.id AS job_id,
                   d.current_version_id,
                   EXISTS(SELECT 1 FROM muse_schedule_sources ms
                          WHERE ms.document_id=d.id AND ms.tenant_id=d.tenant_id) AS website_managed_schedule,
                   COALESCE(d.current_version_id = v.id,false) AS is_current,
                   (v.state NOT IN ('failed','superseded') AND NOT EXISTS (
                       SELECT 1 FROM document_versions newer
                       WHERE newer.document_id=v.document_id
                         AND newer.state NOT IN ('failed','superseded')
                         AND (newer.created_at>v.created_at OR
                              (newer.created_at=v.created_at AND newer.id>v.id))
                   )) AS is_review_target,
                   (SELECT count(*) FROM evidence_chunks c WHERE c.version_id=v.id) AS chunks,
                   (SELECT count(*) FROM evidence_chunks c WHERE c.version_id=v.id
                    AND c.evidence_status='approved') AS approved_chunks,
                   (SELECT count(*) FROM evidence_chunks c WHERE c.version_id=v.id
                    AND c.evidence_status='pending') AS held_chunks
                   FROM document_versions v JOIN documents d ON d.id=v.document_id
                   LEFT JOIN ingestion_jobs j ON j.version_id=v.id
                   WHERE d.tenant_id=%s AND (d.current_version_id IS NOT NULL OR v.state<>'superseded')
                   ORDER BY is_review_target DESC, is_current DESC,
                     v.created_at DESC, v.id DESC LIMIT %s""",
                (tenant_id, limit),
            ).fetchall()

    def remove_document(self, tenant_id: str, version_id: str, reviewer: str) -> dict | None:
        """Remove a manually managed document from the active library.

        Originals and evidence remain available for audit/recovery, but active
        publication and indexing are revoked atomically. Website schedule feeds
        are excluded because the collector would recreate them on its next run.
        """
        if not tenant_id.strip() or not reviewer.strip():
            raise ValueError("Tenant and authorized reviewer are required")
        with self.connect() as db:
            row = db.execute("""SELECT d.id,d.current_version_id,v.source_file,
                    EXISTS(SELECT 1 FROM muse_schedule_sources ms
                           WHERE ms.document_id=d.id AND ms.tenant_id=d.tenant_id) AS website_managed
                FROM documents d JOIN document_versions v ON v.document_id=d.id
                WHERE d.tenant_id=%s AND v.id=%s FOR UPDATE OF d""",
                (tenant_id, version_id)).fetchone()
            if not row:
                return None
            if row["website_managed"]:
                raise ValueError("Muse website schedules are refreshed automatically and cannot be deleted here")
            document_id = row["id"]
            db.execute("""UPDATE ingestion_jobs SET state='failed',claimed_at=NULL,hosted_auto_process=false,
                    last_error='Document removed by administrator',updated_at=now()
                WHERE document_id=%s AND tenant_id=%s""", (document_id, tenant_id))
            db.execute("""UPDATE index_jobs SET state='superseded',updated_at=now()
                WHERE chunk_id IN (SELECT c.id FROM evidence_chunks c JOIN document_versions v ON v.id=c.version_id
                    WHERE v.document_id=%s) AND state<>'superseded'""", (document_id,))
            db.execute("UPDATE document_versions SET state='superseded' WHERE document_id=%s", (document_id,))
            db.execute("UPDATE documents SET current_version_id=NULL WHERE id=%s AND tenant_id=%s",
                       (document_id, tenant_id))
            db.execute("DELETE FROM document_access WHERE document_id=%s AND tenant_id=%s",
                       (document_id, tenant_id))
            db.execute("""INSERT INTO company_action_audit(tenant_id,actor_subject,action,target_id)
                VALUES(%s,%s,'document.operator.removed',%s)""",
                (tenant_id, "operator:" + reviewer, str(document_id)))
            return {"document_id": str(document_id), "source_file": row["source_file"]}

    def list_jobs(self, tenant_id: str, limit: int = 50) -> list[dict]:
        """Read-only operator queue, scoped before counts and pagination."""
        if not tenant_id.strip() or not 1 <= limit <= 100:
            raise ValueError("Tenant and bounded limit are required")
        with self.connect() as db:
            return db.execute("""SELECT j.id,j.document_id,j.version_id,j.state,j.attempts,j.last_error,
                j.hosted_auto_process,j.hosted_error_code,j.hosted_next_attempt_at,
                v.source_file,v.state AS version_state,
                (d.current_version_id=v.id) AS is_current,
                COALESCE((SELECT jsonb_agg(jsonb_build_object('state',s.state,'count',s.n))
                  FROM (SELECT state,count(*) AS n FROM index_jobs WHERE chunk_id IN
                    (SELECT id FROM evidence_chunks WHERE version_id=v.id) GROUP BY state) s),'[]'::jsonb) AS index_states
                FROM ingestion_jobs j JOIN document_versions v ON v.id=j.version_id
                JOIN documents d ON d.id=j.document_id
                WHERE j.tenant_id=%s AND d.tenant_id=%s ORDER BY v.created_at DESC,j.id DESC LIMIT %s""",
                (tenant_id, tenant_id, limit)).fetchall()

    def library(self, tenant_id: str, model_version: str, collection: str) -> list[dict]:
        versions = self.list_versions(tenant_id, 100)
        with self.connect() as db:
            counts = db.execute("""SELECT c.version_id,count(*) AS n FROM approved_current_evidence c
                JOIN index_jobs j ON j.chunk_id=c.id WHERE c.tenant_id=%s AND j.model_version=%s
                AND j.collection_name=%s AND j.state='indexed' GROUP BY c.version_id""",
                (tenant_id, model_version, collection)).fetchall()
        indexed = {str(row["version_id"]): row["n"] for row in counts}
        for version in versions:
            version["indexed_chunks"] = indexed.get(str(version["id"]), 0)
        return versions

    def index_status(self, tenant_id: str, version_id: str) -> list[dict]:
        with self.connect() as db:
            return db.execute(
                """SELECT j.model_version,j.collection_name,j.state,count(*) AS chunks,
                   max(j.updated_at) AS updated_at
                   FROM index_jobs j JOIN evidence_chunks c ON c.id=j.chunk_id
                   JOIN document_versions v ON v.id=c.version_id
                   JOIN documents d ON d.id=v.document_id
                   WHERE d.tenant_id=%s AND v.id=%s
                   GROUP BY j.model_version,j.collection_name,j.state
                   ORDER BY j.model_version,j.state""",
                (tenant_id, version_id),
            ).fetchall()

    def enroll_hosted_indexing(self, tenant_id: str, version_id: str, model_version: str,
                               collection_name: str, *, reset_exhausted: bool = False) -> bool:
        """Durably hand accepted current-version work to the hosted worker.

        Only the authenticated operator console calls this for shared-library
        documents. Temporary provider cooldowns are preserved. An explicit
        operator re-run may reset retryable jobs that reached the attempt cap.
        """
        with self.connect() as db:
            if reset_exhausted:
                db.execute("""UPDATE index_jobs j SET state='queued',attempt_count=0,
                    retryable=true,next_attempt_at=now(),last_error=NULL,updated_at=now()
                    FROM evidence_chunks c,document_versions v,documents d
                    WHERE j.chunk_id=c.id AND c.version_id=v.id AND v.document_id=d.id
                    AND d.tenant_id=%s AND v.id=%s AND d.current_version_id=v.id
                    AND j.model_version=%s AND j.collection_name=%s AND j.state='failed'
                    AND j.retryable AND j.attempt_count>=5""",
                    (tenant_id, version_id, model_version, collection_name))
            pending = db.execute("""SELECT 1 FROM index_jobs j
                JOIN evidence_chunks c ON c.id=j.chunk_id
                JOIN document_versions v ON v.id=c.version_id
                JOIN documents d ON d.id=v.document_id
                WHERE d.tenant_id=%s AND v.id=%s AND d.current_version_id=v.id
                  AND j.model_version=%s AND j.collection_name=%s
                  AND j.state IN ('queued','failed','indexing')
                  AND j.retryable AND j.attempt_count<5 LIMIT 1""",
                (tenant_id, version_id, model_version, collection_name)).fetchone()
            if not pending:
                return False
            enrolled = db.execute("""UPDATE ingestion_jobs SET hosted_auto_process=true,
                hosted_next_attempt_at=now(),hosted_error_code=NULL
                WHERE tenant_id=%s AND version_id=%s RETURNING id""",
                (tenant_id, version_id)).fetchone()
            return bool(enrolled)

    def approved_point(
        self, tenant_id: str, version_id: str, source_chunk_id: str,
        model_version: str, collection_name: str,
    ) -> dict | None:
        """Only currently published, approved and indexed evidence may expose a vector."""
        with self.connect() as db:
            return db.execute(
                """SELECT j.point_id,c.source_chunk_id,c.source_page_start,c.source_page_end,
                   a.source_file,a.source_sha256
                   FROM approved_current_evidence a
                   JOIN evidence_chunks c ON c.id=a.id
                   JOIN index_jobs j ON j.chunk_id=c.id
                   WHERE a.tenant_id=%s AND a.version_id=%s AND c.source_chunk_id=%s
                     AND j.model_version=%s AND j.collection_name=%s AND j.state='indexed'""",
                (tenant_id, version_id, source_chunk_id, model_version, collection_name),
            ).fetchone()

    def retry_job(self, tenant_id: str, job_id: str) -> bool:
        with self.connect() as db:
            row = db.execute(
                """SELECT j.id,j.version_id FROM ingestion_jobs j
                 JOIN document_versions v ON v.id=j.version_id WHERE j.tenant_id=%s
                 AND j.id=%s AND j.state='failed' AND v.state='failed' FOR UPDATE OF j""",
                (tenant_id, job_id),
            ).fetchone()
            if not row:
                return False
            if db.execute(
                """SELECT 1 FROM review_decisions r JOIN evidence_chunks c ON c.id=r.chunk_id
                WHERE c.version_id=%s LIMIT 1""",
                (row["version_id"],),
            ).fetchone():
                raise ValueError("Cannot retry a reviewed version")
            db.execute(
                "UPDATE ingestion_jobs SET state='queued',last_error=NULL,updated_at=now() WHERE id=%s",
                (row["id"],),
            )
            db.execute(
                "UPDATE document_versions SET state='queued' WHERE id=%s", (row["version_id"],)
            )
            return True

    def claim_ingestion(self, lease_seconds: int, job_id: str | None = None) -> dict | None:
        # Expired leases can be claimed again after a worker stops
        with self.connect() as db:
            row = db.execute(
                """SELECT j.id,j.attempts,j.tenant_id,j.document_id,j.version_id,v.original_path,
                     v.source_file,v.schedule_kind,v.source_sha256,v.document_class,v.parse_options,
                     v.parser_version,v.chunker_version
                FROM ingestion_jobs j JOIN document_versions v ON v.id=j.version_id
                WHERE (j.id=%s::uuid OR %s::uuid IS NULL)
                  AND (j.state='queued' OR (j.state='running' AND
                    j.claimed_at < now() - (%s * interval '1 second')))
                ORDER BY j.updated_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED""",
                (job_id, job_id, lease_seconds),
            ).fetchone()
            if row:
                db.execute(
                    """UPDATE ingestion_jobs SET state='running',attempts=attempts+1,
                    claimed_at=now(),updated_at=now(),last_error=NULL WHERE id=%s""",
                    (row["id"],),
                )
                db.execute(
                    "UPDATE document_versions SET state='parsing' WHERE id=%s", (row["version_id"],)
                )
                row["attempts"] += 1
            return row

    def heartbeat_ingestion(self, job_id, attempts: int) -> bool:
        with self.connect() as db:
            return bool(db.execute(
                """UPDATE ingestion_jobs SET claimed_at=now() WHERE id=%s AND attempts=%s
                   AND state='running' RETURNING id""", (job_id, attempts)
            ).fetchone())

    def complete_ingestion(
        self,
        job: dict,
        parsed,
        chunks: list[MarkdownChunk],
        schedule_rows: list[dict],
        artifact_path: str,
        duration_seconds: float = 0.0,
    ) -> None:
        version_id = job["version_id"]
        with self.connect() as db:
            lease = db.execute(
                """SELECT 1 FROM ingestion_jobs WHERE id=%s AND attempts=%s
                   AND state='running' FOR UPDATE""", (job["id"], job["attempts"])
            ).fetchone()
            if not lease:
                raise ValueError("Ingestion lease changed during processing")
            # A retry can replace partial rows only before any human review
            if db.execute(
                "SELECT 1 FROM review_decisions r JOIN evidence_chunks c ON c.id=r.chunk_id WHERE c.version_id=%s LIMIT 1",
                (version_id,),
            ).fetchone():
                raise ValueError("Cannot reparse a version with recorded review decisions")
            db.execute(
                "DELETE FROM index_jobs WHERE chunk_id IN (SELECT id FROM evidence_chunks WHERE version_id=%s)",
                (version_id,),
            )
            db.execute("DELETE FROM evidence_chunks WHERE version_id=%s", (version_id,))
            db.execute("DELETE FROM schedule_rows WHERE version_id=%s", (version_id,))
            if parsed.metadata.content_sha256 != job["source_sha256"]:
                raise ValueError("Stored original changed since submission")
            db.execute(
                """UPDATE document_versions SET normalized_sha256=%s,artifact_path=%s,
                         schedule_kind=%s,state=%s WHERE id=%s""",
                (
                    parsed.metadata.normalized_sha256,
                    artifact_path,
                    parsed.metadata.schedule_kind,
                    "approved" if schedule_rows else "review_needed",
                    version_id,
                ),
            )
            if job["document_class"] == "schedule":
                if not schedule_rows or any(row.get("schedule_kind", parsed.metadata.schedule_kind) not in ("full", "shared") for row in schedule_rows):
                    raise ValueError("Schedule kind requires explicit Full/Shared classification")
                # Send schedule rows in one database batch
                db.cursor().executemany(
                    """INSERT INTO schedule_rows(version_id,tenant_id,document_id,
                        source_row_number,schedule_kind,technology_nm,flavor,trial_deadline,final_deadline,
                        tapeout_date,estimated_ship_date,source_sheet) VALUES
                        (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        (
                            version_id,
                            job["tenant_id"],
                            job["document_id"],
                            row["source_row_number"],
                            row.get("schedule_kind", parsed.metadata.schedule_kind),
                            row["technology_nm"],
                            row["flavor"],
                            row["trial_deadline"],
                            row["final_deadline"],
                            row["tapeout_date"],
                            row["estimated_ship_date"],
                            row.get("source_sheet", ""),
                        )
                        for row in schedule_rows
                    ),
                )
                self._publish(db, job["tenant_id"], job["document_id"], version_id)
                status = "ready"
            else:
                # The database ID includes the version so two documents can share source bytes
                db.cursor().executemany(
                    """INSERT INTO evidence_chunks(id,version_id,source_chunk_id,
                        source_page_start,source_page_end,heading_path,warning_codes,chunk_type,
                        evidence_status,review_required,evidence_text,source_anchor,parser_backend,
                        parser_version,chunker_version,category,faq_question,table_row_number,
                        chunk_index,unit_id,part_index,part_count)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        (
                            str(uuid5(POINT_NAMESPACE, f"{version_id}|{chunk.chunk_id}")),
                            version_id,
                            chunk.chunk_id,
                            chunk.source_page_start,
                            chunk.source_page_end,
                            json.dumps(chunk.heading_path),
                            json.dumps(_page_warning_codes(parsed, chunk)),
                            chunk.chunk_type,
                            chunk.evidence_status,
                            chunk.review_required,
                            chunk.text,
                            chunk.unit_id or chunk.chunk_id,
                            parsed.strategy_used,
                            parsed.metadata.parser_version,
                            chunk.chunker_version,
                            chunk.category,
                            chunk.faq_question,
                            chunk.table_row_number,
                            chunk.index,
                            chunk.unit_id,
                            chunk.part_index,
                            chunk.part_count,
                        )
                        for chunk in chunks
                    ),
                )
                status = "review_needed"
            db.execute(
                """UPDATE ingestion_jobs SET state=%s,updated_at=now(),claimed_at=NULL,
                          duration_seconds=%s WHERE id=%s""",
                (status, duration_seconds, job["id"]),
            )

    def record_embedding_batch(
        self, model_version: str, chunk_count: int, duration_seconds: float
    ) -> None:
        with self.connect() as db:
            db.execute(
                """INSERT INTO worker_metrics(id,kind,model_version,embedding_calls,
                chunk_count,duration_seconds) VALUES (%s,'embedding_batch',%s,1,%s,%s)""",
                (uuid4(), model_version, chunk_count, duration_seconds),
            )

    def metrics(self) -> dict:
        with self.connect() as db:
            return db.execute("""SELECT
                (SELECT count(*) FROM ingestion_jobs WHERE state IN ('ready','review_needed')) AS ingested_jobs,
                (SELECT coalesce(sum(duration_seconds),0) FROM ingestion_jobs) AS ingestion_seconds,
                (SELECT coalesce(sum(embedding_calls),0) FROM worker_metrics) AS embedding_calls,
                (SELECT coalesce(sum(chunk_count),0) FROM worker_metrics) AS embedded_chunks,
                (SELECT pg_total_relation_size('documents') + pg_total_relation_size('document_versions')
                      + pg_total_relation_size('evidence_chunks') + pg_total_relation_size('schedule_rows')
                      + pg_total_relation_size('review_decisions') + pg_total_relation_size('index_jobs'))
                  AS postgres_bytes""").fetchone()

    @staticmethod
    def _publish(db, tenant_id: str, document_id, version_id):
        # The current pointer changes in the same transaction as supersession
        doc = db.execute(
            "SELECT current_version_id FROM documents WHERE id=%s AND tenant_id=%s FOR UPDATE",
            (document_id, tenant_id),
        ).fetchone()
        if not doc:
            raise ValueError("Document does not belong to this tenant")
        old = doc["current_version_id"]
        if old != version_id:
            db.execute(
                "UPDATE documents SET current_version_id=%s WHERE id=%s AND tenant_id=%s",
                (version_id, document_id, tenant_id),
            )
            if old:
                db.execute("UPDATE document_versions SET state='superseded' WHERE id=%s", (old,))
                db.execute(
                    """UPDATE index_jobs SET state='superseded' WHERE chunk_id IN
                    (SELECT id FROM evidence_chunks WHERE version_id=%s)""",
                    (old,),
                )

    def accept_clean_text(self, tenant_id: str, version_id: str, source_chunk_ids=None) -> dict:
        """Accept only clean, never-reviewed text; never undo a person's decision."""
        with self.connect() as db:
            version = db.execute("""SELECT v.* FROM document_versions v JOIN documents d ON d.id=v.document_id
                WHERE d.tenant_id=%s AND v.id=%s FOR UPDATE OF d""", (tenant_id, version_id)).fetchone()
            if (not version or version["document_class"] != "document"
                    or version["state"] not in {"review_needed", "approved", "indexing", "indexed"}):
                raise ValueError("Parsed document unavailable for this tenant")
            if checksum(Path(version["original_path"])) != version["source_sha256"]:
                raise ValueError("Original source changed; submit a new version")
            verified_markdown(Path(version["artifact_path"]), version["normalized_sha256"])
            rows = db.execute("""SELECT c.* FROM evidence_chunks c WHERE c.version_id=%s
                AND c.evidence_status='pending' AND NOT EXISTS
                (SELECT 1 FROM review_decisions r WHERE r.chunk_id=c.id)
                ORDER BY c.id FOR UPDATE OF c""", (version_id,)).fetchall()
            accepted = 0
            for row in rows:
                if source_chunk_ids is not None and row["source_chunk_id"] not in source_chunk_ids:
                    continue
                # Scope legacy page-wide warnings at decision time. Stored
                # evidence/provenance and prior review decisions stay immutable.
                codes = _chunk_warning_codes(row["warning_codes"], row["chunk_type"], row["review_required"])
                if not clean_text_eligible(row["evidence_text"], row["chunk_type"], row["review_required"],
                                           row["evidence_status"], codes):
                    continue
                db.execute("""INSERT INTO review_decisions
                    (id,chunk_id,decision,source_verified,reviewer,rationale,approval_basis)
                    VALUES (%s,%s,'approved',false,'ingestion-policy',%s,%s)""",
                    (uuid4(), row["id"], "Automatic clean-text acceptance; no human source check claimed", CLEAN_TEXT_POLICY))
                db.execute("UPDATE evidence_chunks SET evidence_status='approved' WHERE id=%s", (row["id"],))
                accepted += 1
            counts = db.execute("""SELECT count(*) FILTER (WHERE evidence_status='approved') AS accepted,
                count(*) FILTER (WHERE evidence_status='pending') AS held,
                count(*) FILTER (WHERE evidence_status IN ('rejected','excluded')) AS excluded
                FROM evidence_chunks WHERE version_id=%s""", (version_id,)).fetchone()
            return {"newly_accepted": accepted, **counts, "policy": CLEAN_TEXT_POLICY}

    def record_review(
        self,
        tenant_id: str,
        version_id: str,
        source_chunk_id: str,
        decision: str,
        reviewer: str,
        rationale: str,
        source_verified: bool,
    ) -> None:
        self.record_reviews(tenant_id, version_id, [source_chunk_id], decision,
                            reviewer, rationale, source_verified)

    def record_reviews(
        self, tenant_id: str, version_id: str, source_chunk_ids: list[str],
        decision: str, reviewer: str, rationale: str, source_verified: bool,
    ) -> int:
        """Explicit selection, one transaction, and a separate audit entry per chunk."""
        if (not source_chunk_ids or len(source_chunk_ids) > 100
                or len(set(source_chunk_ids)) != len(source_chunk_ids)):
            raise ValueError("Select 1 to 100 distinct chunks from this version")
        if (
            decision not in ("approved", "rejected")
            or not reviewer.strip()
            or not rationale.strip()
        ):
            raise ValueError("Decision, reviewer, and rationale are required")
        if decision == "approved" and not source_verified:
            raise ValueError("Source verification is required for indexing")
        # Lock the chunk so indexing cannot race a changed review decision
        with self.connect() as db:
            # All publication/review operations lock the document before its chunks.
            # Matching the worker's lock order avoids deadlocks during revocation.
            db.execute("""SELECT d.id FROM documents d JOIN document_versions v ON v.document_id=d.id
                       WHERE d.tenant_id=%s AND v.id=%s FOR UPDATE OF d""",
                       (tenant_id, version_id)).fetchone()
            rows = db.execute(
                """SELECT c.id,c.evidence_text,c.evidence_status,d.current_version_id
                FROM evidence_chunks c JOIN document_versions v ON v.id=c.version_id
                JOIN documents d ON d.id=v.document_id WHERE d.tenant_id=%s AND v.id=%s
                AND c.source_chunk_id=ANY(%s) ORDER BY c.id FOR UPDATE OF c""",
                (tenant_id, version_id, source_chunk_ids),
            ).fetchall()
            if len(rows) != len(source_chunk_ids) or any(row["evidence_status"] == "excluded" for row in rows):
                raise ValueError("Chunk unavailable for this tenant or excluded")
            for row in rows:
                if (decision == "approved" and "Visual evidence on page" in row["evidence_text"]
                        and "no verified description" in row["evidence_text"]):
                    raise ValueError("Visual-gap placeholders cannot be approved")
                db.execute(
                    """INSERT INTO review_decisions(id,chunk_id,decision,source_verified,reviewer,rationale)
                              VALUES (%s,%s,%s,%s,%s,%s)""",
                    (uuid4(), row["id"], decision, source_verified, reviewer, rationale),
                )
                db.execute(
                    "UPDATE evidence_chunks SET evidence_status=%s WHERE id=%s", (decision, row["id"])
                )
                if row["current_version_id"] == UUID(version_id):
                    if decision == "approved":
                        db.execute(
                            "UPDATE index_jobs SET state='queued',retryable=true,attempt_count=0,next_attempt_at=now() WHERE chunk_id=%s AND state='superseded'",
                            (row["id"],),
                        )
                    else:
                        db.execute(
                            "UPDATE index_jobs SET state='superseded' WHERE chunk_id=%s", (row["id"],)
                        )
        return len(rows)

    def review_summary(self, tenant_id: str, version_id: str) -> dict | None:
        """Return an aggregate-only preview before an explicit document review."""
        with self.connect() as db:
            version = db.execute(
                """SELECT COALESCE(d.current_version_id=v.id,false) AS is_current,
                          (v.state NOT IN ('failed','superseded') AND NOT EXISTS (
                              SELECT 1 FROM document_versions newer
                              WHERE newer.document_id=v.document_id
                                AND newer.state NOT IN ('failed','superseded')
                                AND (newer.created_at>v.created_at OR
                                     (newer.created_at=v.created_at AND newer.id>v.id))
                          )) AS is_review_target
                   FROM document_versions v JOIN documents d ON d.id=v.document_id
                   WHERE d.tenant_id=%s AND v.id=%s""", (tenant_id, version_id)
            ).fetchone()
            if not version:
                return None
            counts = db.execute(
                """SELECT count(*) FILTER (WHERE evidence_status='pending') AS pending,
                          count(*) FILTER (WHERE evidence_status='approved') AS approved,
                          count(*) FILTER (WHERE evidence_status='rejected') AS rejected,
                          count(*) FILTER (WHERE evidence_status='excluded') AS excluded,
                          count(*) FILTER (WHERE evidence_status='pending' AND review_required) AS source_check_required,
                          count(*) FILTER (WHERE evidence_status='pending'
                            AND POSITION('Visual evidence on page' IN evidence_text)>0
                            AND POSITION('no verified description' IN evidence_text)>0) AS visual_gaps
                   FROM evidence_chunks WHERE version_id=%s""", (version_id,)
            ).fetchone()
            warnings = db.execute(
                """SELECT warning.code,count(*) AS passages
                   FROM evidence_chunks c
                   CROSS JOIN LATERAL jsonb_array_elements_text(c.warning_codes) AS warning(code)
                   WHERE c.version_id=%s AND c.evidence_status='pending'
                   GROUP BY warning.code ORDER BY count(*) DESC,warning.code""", (version_id,)
            ).fetchall()
            return {**counts, "is_current": version["is_current"],
                    "is_review_target": version["is_review_target"],
                    "warnings": {row["code"]: row["passages"] for row in warnings}}

    def approve_pending_document(
        self, tenant_id: str, version_id: str, expected_pending: int,
        reviewer: str, rationale: str,
    ) -> dict:
        """Approve all held evidence in one current version, retaining visual gaps.

        The caller must require an explicit whole-source verification confirmation.
        The count is checked under the document lock to prevent stale UI approval.
        """
        if not reviewer.strip() or not rationale.strip():
            raise ValueError("Reviewer and audit note are required")
        if not 1 <= expected_pending <= 10000:
            raise ValueError("Whole-document review must contain 1 to 10,000 pending passages")
        with self.connect() as db:
            version = db.execute(
                """SELECT d.id,d.current_version_id,
                          (v.state NOT IN ('failed','superseded') AND NOT EXISTS (
                              SELECT 1 FROM document_versions newer
                              WHERE newer.document_id=v.document_id
                                AND newer.state NOT IN ('failed','superseded')
                                AND (newer.created_at>v.created_at OR
                                     (newer.created_at=v.created_at AND newer.id>v.id))
                          )) AS is_review_target
                   FROM documents d
                   JOIN document_versions v ON v.document_id=d.id
                   WHERE d.tenant_id=%s AND v.id=%s FOR UPDATE OF d""",
                (tenant_id, version_id),
            ).fetchone()
            if not version:
                raise ValueError("Document version not found for this workspace")
            if not version["is_review_target"]:
                raise ValueError("This is not the latest reviewable source version. Select the latest source version before reviewing")
            rows = db.execute(
                """SELECT id,evidence_text FROM evidence_chunks
                   WHERE version_id=%s AND evidence_status='pending' ORDER BY chunk_index,id
                   FOR UPDATE""", (version_id,)
            ).fetchall()
            if len(rows) != expected_pending:
                raise ValueError("The pending passage count changed. Refresh review and confirm again")
            visual_gap_ids = {row["id"] for row in rows if (
                "Visual evidence on page" in row["evidence_text"]
                and "no verified description" in row["evidence_text"]
            )}
            approvable = [row for row in rows if row["id"] not in visual_gap_ids]
            for row in approvable:
                db.execute(
                    """INSERT INTO review_decisions
                       (id,chunk_id,decision,source_verified,reviewer,rationale)
                       VALUES (%s,%s,'approved',true,%s,%s)""",
                    (uuid4(), row["id"], reviewer, rationale),
                )
                db.execute("UPDATE evidence_chunks SET evidence_status='approved' WHERE id=%s", (row["id"],))
                db.execute(
                    """UPDATE index_jobs SET state='queued',retryable=true,attempt_count=0,next_attempt_at=now()
                       WHERE chunk_id=%s AND state='superseded'""", (row["id"],)
                )
        return {"recorded": len(approvable), "left_pending": len(visual_gap_ids)}

    def publish(
        self,
        tenant_id: str,
        document_id: str,
        version_id: str,
        model_version: str,
        collection_name: str = "gsme_evidence_v1",
    ) -> int:
        with self.connect() as db:
            version = db.execute(
                """SELECT v.id FROM document_versions v JOIN documents d ON d.id=v.document_id
                WHERE d.tenant_id=%s AND d.id=%s AND v.id=%s AND v.document_class='document'
                  AND v.state IN ('review_needed','approved','indexing','indexed') FOR UPDATE OF d""",
                (tenant_id, document_id, version_id),
            ).fetchone()
            if not version:
                raise ValueError("Version unavailable for this tenant")
            approved = db.execute(
                """SELECT c.id FROM evidence_chunks c JOIN LATERAL
                (SELECT decision,source_verified,approval_basis FROM review_decisions WHERE chunk_id=c.id
                 ORDER BY decision_order DESC LIMIT 1) r ON true
                WHERE c.version_id=%s AND c.evidence_status='approved'
                  AND r.decision='approved'
                  AND evidence_acceptance_allowed(r.source_verified,r.approval_basis,c.review_required,
                                                  c.warning_codes,c.chunk_type,c.evidence_text)
                  AND NOT (position('Visual evidence on page' in c.evidence_text)>0
                      AND position('no verified description' in c.evidence_text)>0)""",
                (version_id,),
            ).fetchall()
            if not approved:
                raise ValueError("At least one source-verified approved chunk is required")
            # Publishing is separate from review and moves one logical pointer
            self._publish(db, tenant_id, UUID(document_id), UUID(version_id))
            db.execute("UPDATE document_versions SET state='approved' WHERE id=%s", (version_id,))
            for item in approved:
                prior = db.execute(
                    """SELECT collection_name FROM index_jobs
                    WHERE chunk_id=%s AND model_version=%s""",
                    (item["id"], model_version),
                ).fetchone()
                if prior and prior["collection_name"] != collection_name:
                    raise ValueError("Collection migration requires a new model/index version")
                # A repeat publish gets the same point ID and index job
                point_id = uuid5(
                    POINT_NAMESPACE, f"{tenant_id}|{version_id}|{item['id']}|{model_version}"
                )
                db.execute(
                    """INSERT INTO index_jobs(id,chunk_id,model_version,point_id,state,collection_name)
                    VALUES (%s,%s,%s,%s,'queued',%s) ON CONFLICT (chunk_id,model_version) DO UPDATE
                    SET state=CASE WHEN index_jobs.state IN ('indexed','indexing')
                              THEN index_jobs.state ELSE 'queued' END,
                        attempt_count=CASE WHEN index_jobs.state IN ('failed','superseded')
                                      THEN 0 ELSE index_jobs.attempt_count END,
                        retryable=true,last_error=NULL,next_attempt_at=now()""",
                    (uuid4(), item["id"], model_version, point_id, collection_name),
                )
            return len(approved)

    def claim_index_jobs(
        self,
        limit: int,
        lease_seconds: int,
        model_version: str,
        collection_name: str,
        tenant_id: str | None = None,
        version_id: str | None = None,
    ) -> list[dict]:
        with self.connect() as db:
            rows = db.execute(
                """SELECT j.id,j.attempt_count,j.chunk_id,j.point_id,j.model_version,c.source_chunk_id,
                   c.evidence_text,c.source_page_start,c.source_page_end,c.category,c.heading_path,
                   c.faq_question,c.table_row_number,c.chunk_type,c.review_required,c.source_verified,c.approval_basis,
                   v.id AS version_id,v.source_sha256,v.source_file,
                   d.id AS document_id,d.tenant_id
                FROM index_jobs j JOIN approved_current_evidence c ON c.id=j.chunk_id
                JOIN document_versions v ON v.id=c.version_id JOIN documents d ON d.id=v.document_id
                WHERE j.model_version=%s AND j.collection_name=%s
                  AND (%s::text IS NULL OR d.tenant_id=%s)
                   AND (%s::uuid IS NULL OR v.id=%s::uuid)
                  AND j.state IN ('queued','failed','indexing')
                  AND j.retryable AND j.attempt_count < 5
                  AND (j.state!='indexing' OR j.claimed_at < now()-(%s*interval '1 second'))
                  AND j.next_attempt_at <= now() ORDER BY j.updated_at
                LIMIT %s FOR UPDATE OF j SKIP LOCKED""",
                (model_version, collection_name, tenant_id, tenant_id,
                 version_id, version_id, lease_seconds, limit),
            ).fetchall()
            for row in rows:
                db.execute(
                    "UPDATE index_jobs SET state='indexing',claimed_at=now(),attempt_count=attempt_count+1,updated_at=now() WHERE id=%s",
                    (row["id"],),
                )
                row["attempt_count"] += 1
            return rows

    def heartbeat_index(self, jobs: list[dict]) -> bool:
        with self.connect() as db:
            for job in jobs:
                valid = db.execute(
                    """UPDATE index_jobs SET claimed_at=now() WHERE id=%s AND attempt_count=%s
                       AND state='indexing' RETURNING id""",
                    (job["id"], job["attempt_count"]),
                ).fetchone()
                if not valid:
                    return False
        return True

    def is_source_current_approved(
        self, tenant_id: str, version_id: str, source_chunk_id: str
    ) -> bool:
        with self.connect() as db:
            return bool(
                db.execute(
                    """SELECT 1 FROM approved_current_evidence WHERE tenant_id=%s
                 AND version_id=%s AND source_chunk_id=%s""",
                    (tenant_id, version_id, source_chunk_id),
                ).fetchone()
            )

    def index_done(self, job_id, attempt_count: int, *, error: str | None = None,
                   retryable: bool = True, retry_after_seconds: float = 0):
        with self.connect() as db:
            if error:
                db.execute(
                    """UPDATE index_jobs SET state='failed',last_error=%s,retryable=%s,claimed_at=NULL,
                  next_attempt_at=now()+(LEAST(3600, GREATEST(POWER(2,LEAST(attempt_count,10)),%s)) * interval '1 second'),
                  updated_at=now() WHERE id=%s AND attempt_count=%s AND state='indexing'""",
                    (error[:500], retryable, retry_after_seconds, job_id, attempt_count),
                )
            else:
                db.execute(
                    """UPDATE index_jobs SET state='indexed',last_error=NULL,claimed_at=NULL,
                  updated_at=now() WHERE id=%s AND attempt_count=%s AND state='indexing'""",
                    (job_id, attempt_count),
                )

    def mark_indexed_versions(self, version_ids: list):
        # Run after job-completion transactions release their locks. Publication
        # locks the version before its jobs, so reversing that order can deadlock.
        with self.connect() as db:
            db.execute("""UPDATE document_versions v SET state='indexed'
                WHERE v.id=ANY(%s) AND v.state IN ('approved','indexing','indexed')
                  AND EXISTS (SELECT 1 FROM index_jobs j JOIN evidence_chunks c ON c.id=j.chunk_id
                              WHERE c.version_id=v.id AND j.state='indexed')
                  AND NOT EXISTS (SELECT 1 FROM index_jobs j JOIN evidence_chunks c ON c.id=j.chunk_id
                                  WHERE c.version_id=v.id AND j.state IN ('queued','indexing','failed'))""",
                (version_ids,))

    def allowed_hits(
        self, tenant_id: str, point_ids: list[str], model_version: str, collection_name: str
    ) -> dict[str, dict]:
        if not point_ids:
            return {}
        with self.connect() as db:
            rows = db.execute(
                """SELECT j.point_id,c.evidence_text,c.source_chunk_id,
                 c.source_page_start,c.source_page_end,c.category,c.table_row_number,
                 c.document_id,c.version_id,c.source_file,c.source_sha256,c.heading_path,
                 c.faq_question,c.unit_id,c.part_index,c.part_count,c.review_required,
                 c.parser_backend,c.parser_version,c.chunker_version,c.chunk_type,c.chunk_index,
                 c.warning_codes,c.source_anchor,c.approval_order,c.source_verified,c.approval_basis
                 FROM approved_current_evidence c JOIN index_jobs j ON j.chunk_id=c.id
                 WHERE c.tenant_id=%s AND j.point_id=ANY(%s) AND j.model_version=%s
                   AND j.collection_name=%s AND j.state='indexed'""",
                (tenant_id, [UUID(i) for i in point_ids], model_version, collection_name),
            ).fetchall()
            return {str(row["point_id"]): row for row in rows}

    def retrieval_scope(self, tenant_id: str, model_version: str, collection_name: str,
                        document_id: str | None = None, category: str | None = None,
                        source_file: str | None = None) -> list[str]:
        """Authoritative point prefilter, including exact optional source facets."""
        query = """SELECT j.point_id FROM approved_current_evidence c
            JOIN index_jobs j ON j.chunk_id=c.id WHERE c.tenant_id=%s
            AND j.model_version=%s AND j.collection_name=%s AND j.state='indexed'"""
        values = [tenant_id, model_version, collection_name]
        for field, value in (("document_id", document_id), ("category", category), ("source_file", source_file)):
            if value is not None:
                query += f" AND c.{field}=%s"  # Names are fixed above; user values are parameters.
                values.append(value)
        with self.connect() as db:
            rows = db.execute(query + " LIMIT 100001", values).fetchall()
            if len(rows) > 100000:
                raise ValueError("Retrieval scope exceeds 100000 points; narrow document/category filters")
            return [str(row["point_id"]) for row in rows]

    def retrieval_parts(self, tenant_id: str, version_id: str, unit_id: str,
                        model_version: str, collection_name: str) -> list[str]:
        # Bound context expansion. Missing, unindexed, revoked or excess parts
        # make context incomplete; they are never silently represented as whole.
        with self.connect() as db:
            rows = db.execute("""SELECT j.point_id FROM approved_current_evidence c
                JOIN index_jobs j ON j.chunk_id=c.id WHERE c.tenant_id=%s
                AND c.version_id=%s AND c.unit_id=%s AND j.model_version=%s
                AND j.collection_name=%s AND j.state='indexed'
                ORDER BY c.part_index LIMIT 20""",
                (tenant_id, version_id, unit_id, model_version, collection_name)).fetchall()
            return [str(row["point_id"]) for row in rows]

    def comparison_context(self, tenant_id, version_id, source_chunk_id):
        """Approved prose in the retrieved comparison section, not a new vector hit.

        A page break must not hide the other half of a comparison. The indexed
        anchor stays mandatory; contextual prose needs current approval, but no
        separate embedding. Tables, held evidence and distant sections stay out.
        """
        with self.connect() as db:
            return db.execute("""SELECT c.* FROM approved_current_evidence c
                JOIN approved_current_evidence anchor ON anchor.version_id=c.version_id
                  AND anchor.heading_path=c.heading_path AND anchor.tenant_id=c.tenant_id
                WHERE anchor.tenant_id=%s AND anchor.version_id=%s AND anchor.source_chunk_id=%s
                  AND c.chunk_type='section' AND NOT c.review_required AND c.part_count=1
                  AND c.chunk_index BETWEEN anchor.chunk_index-6 AND anchor.chunk_index+6
                  AND c.source_page_start BETWEEN anchor.source_page_start-1 AND anchor.source_page_start+1
                  AND c.source_chunk_id<>anchor.source_chunk_id
                ORDER BY abs(c.chunk_index-anchor.chunk_index),c.chunk_index LIMIT 6""",
                (tenant_id, version_id, source_chunk_id)).fetchall()

    def has_indexed_evidence(self, tenant_id: str, model_version: str, collection_name: str) -> bool:
        with self.connect() as db:
            return bool(db.execute("""SELECT 1 FROM approved_current_evidence c
                JOIN index_jobs j ON j.chunk_id=c.id WHERE c.tenant_id=%s
                AND j.model_version=%s AND j.collection_name=%s AND j.state='indexed' LIMIT 1""",
                (tenant_id, model_version, collection_name)).fetchone())

    def indexed_points(self, tenant_id: str, version_id: str, model_version: str,
                       collection_name: str, after=None) -> list[dict]:
        with self.connect() as db:
            return db.execute("""SELECT j.id,j.point_id FROM index_jobs j
                JOIN approved_current_evidence c ON c.id=j.chunk_id
                WHERE c.tenant_id=%s AND c.version_id=%s AND j.model_version=%s
                  AND j.collection_name=%s AND j.state='indexed'
                  AND (%s::uuid IS NULL OR j.id>%s::uuid) ORDER BY j.id LIMIT 100""",
                (tenant_id, version_id, model_version, collection_name, after, after)).fetchall()

    def requeue_missing_points(self, job_ids: list) -> int:
        if not job_ids:
            return 0
        with self.connect() as db:
            return db.execute("""UPDATE index_jobs SET state='queued',attempt_count=0,retryable=true,
                last_error='missing_derived_point',next_attempt_at=now(),updated_at=now()
                WHERE id=ANY(%s) AND state='indexed'
                  AND chunk_id IN (SELECT id FROM approved_current_evidence)""", (job_ids,)).rowcount

    def schedules(
        self,
        tenant_id: str,
        schedule_kind: str,
        *,
        technology_nm: int | None = None,
        flavor: str | None = None,
        tapeout_on_or_after: date | None = None,
        document_id: str | None = None,
        limit: int = 100,
    ) -> list[dict]:
        if (
            not tenant_id.strip()
            or schedule_kind not in ("full", "shared")
            or not 1 <= limit <= 1000
        ):
            raise ValueError("Tenant, Full/Shared kind and bounded limit are required")
        # Only add filters the caller uses so the exact indexes stay useful
        query = """SELECT r.document_id,r.version_id,r.source_row_number,r.schedule_kind,
                    r.technology_nm,r.flavor,r.trial_deadline,r.final_deadline,r.tapeout_date,
                    r.estimated_ship_date,v.source_file,v.source_sha256
                FROM schedule_rows r JOIN documents d ON d.id=r.document_id
                JOIN document_versions v ON v.id=r.version_id
                WHERE r.tenant_id=%s AND d.tenant_id=%s AND d.current_version_id=r.version_id
                  AND r.schedule_kind=%s"""
        values: list = [tenant_id, tenant_id, schedule_kind]
        if document_id:
            query += " AND r.document_id=%s::uuid"
            values.append(document_id)
        if technology_nm is not None:
            query += " AND r.technology_nm=%s"
            values.append(technology_nm)
        if flavor:
            query += " AND lower(r.flavor)=lower(%s)"
            values.append(flavor)
        if tapeout_on_or_after:
            query += " AND r.tapeout_date >= %s"
            values.append(tapeout_on_or_after)
        query += " ORDER BY r.tapeout_date,r.document_id,r.source_row_number LIMIT %s"
        values.append(limit)
        with self.connect() as db:
            return db.execute(query, values).fetchall()

    def schedule_search(self, tenant_id, query, document_id=None, *, allowed_documents=None):
        """Count and page the same current-version snapshot with exact SQL.

        Only a validated milestone identifier enters SQL; all user values are
        bound parameters. Window ranking keeps every row on a nearest date.
        """
        from gsme_rag.retrieval.schedules import ScheduleQuery
        if not tenant_id.strip() or not isinstance(query, ScheduleQuery):
            raise ValueError("Tenant and validated schedule filters are required")
        field = query.date_field
        if field not in {"trial_deadline", "final_deadline", "tapeout_date", "estimated_ship_date"}:
            raise ValueError("Unsupported milestone")
        scope = """FROM schedule_rows r JOIN documents d ON d.id=r.document_id
            JOIN document_versions v ON v.id=r.version_id
            WHERE r.tenant_id=%s AND d.tenant_id=%s AND d.current_version_id=r.version_id
              AND v.document_class='schedule' AND v.state IN ('approved','indexing','indexed')"""
        values = [tenant_id, tenant_id]
        from gsme_rag.schedules.sync import enabled as muse_sync_enabled
        if muse_sync_enabled():
            scope += " AND EXISTS (SELECT 1 FROM muse_schedule_sources ms WHERE ms.tenant_id=r.tenant_id AND ms.document_id=r.document_id)"
        if allowed_documents is not None:
            scope += " AND r.document_id=ANY(%s::uuid[])"
            values.append(allowed_documents)
        if document_id:
            scope += " AND r.document_id=%s::uuid"
            values.append(document_id)
        if query.schedule_kind != "both":
            scope += " AND r.schedule_kind=%s"
            values.append(query.schedule_kind)
        where, filters = "", []
        if query.technology_nm is not None:
            where += " AND r.technology_nm=%s"
            filters.append(query.technology_nm)
        if query.flavor is not None:
            where += " AND lower(r.flavor)=lower(%s)"
            filters.append(query.flavor)
        if query.date_from:
            where += f" AND r.{field} >= %s"
            filters.append(query.date_from)
        if query.date_to:
            where += f" AND r.{field} <= %s"
            filters.append(query.date_to)
        if query.deadline_status != "all":
            where += " AND r.final_deadline " + (">=" if query.deadline_status == "open" else "<") + " %s"
            filters.append(query.as_of)
        cte = f"""WITH selected AS (SELECT r.*,v.source_file,v.source_sha256,
            v.normalized_sha256,v.created_at AS imported_at,
            dense_rank() OVER (ORDER BY r.{field}) AS date_rank {scope + where}) """
        rank_filter = " WHERE date_rank <= %s" if query.next_dates else ""
        params = values + filters + ([query.next_dates] if query.next_dates else [])
        with self.connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            sources = db.execute("""SELECT DISTINCT r.document_id,r.version_id,v.source_file,
                v.source_sha256,v.normalized_sha256,v.created_at AS imported_at """ + scope +
                " ORDER BY r.document_id,r.version_id", values).fetchall()
            total = db.execute(cte + "SELECT count(*) AS n FROM selected" + rank_filter, params).fetchone()["n"]
            rows = db.execute(cte + "SELECT * FROM selected" + rank_filter +
                f" ORDER BY {field},schedule_kind,technology_nm,lower(flavor),document_id,source_sheet,source_row_number LIMIT %s OFFSET %s",
                params + [query.limit, query.offset]).fetchall()
        for row in rows:
            row.pop("date_rank", None)
        return {"rows": rows, "total": total, "sources": sources}

    def schedule_catalog(self, tenant_id, document_id=None):
        """Discover exact available fields without sending the schedule to an API."""
        if not tenant_id.strip():
            raise ValueError("Tenant is required")
        scope = """ FROM schedule_rows r JOIN documents d ON d.id=r.document_id
            JOIN document_versions v ON v.id=r.version_id
            WHERE r.tenant_id=%s AND d.tenant_id=%s AND d.current_version_id=r.version_id
              AND v.document_class='schedule' AND v.state IN ('approved','indexing','indexed')"""
        values = [tenant_id, tenant_id]
        if document_id:
            scope += " AND r.document_id=%s::uuid"
            values.append(document_id)
        with self.connect() as db:
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            facets = db.execute("SELECT DISTINCT r.schedule_kind,r.technology_nm,r.flavor" + scope +
                               " ORDER BY r.schedule_kind,r.technology_nm,r.flavor LIMIT 1001", values).fetchall()
            sources = db.execute("""SELECT r.document_id,r.version_id,v.source_file,v.source_sha256,
                r.schedule_kind,r.source_sheet,count(*) AS row_count,min(r.tapeout_date) AS first_tapeout,
                max(r.tapeout_date) AS last_tapeout,v.created_at AS imported_at""" + scope +
                " GROUP BY r.document_id,r.version_id,v.source_file,v.source_sha256,r.schedule_kind,r.source_sheet,v.created_at"
                " ORDER BY r.document_id,r.schedule_kind,r.source_sheet LIMIT 1001", values).fetchall()
        return {"facets": facets[:1000], "facets_has_more": len(facets) > 1000,
                "sources": sources[:1000], "sources_has_more": len(sources) > 1000}

    def estimated_vector_bytes(self, dimension: int) -> int:
        with self.connect() as db:
            row = db.execute("""SELECT count(*) AS n,coalesce(sum(octet_length(c.evidence_text)),0) AS text_bytes
                FROM index_jobs j JOIN evidence_chunks c ON c.id=j.chunk_id
                WHERE j.state='indexed'""").fetchone()
            return row["n"] * dimension * 4 + row["text_bytes"]
