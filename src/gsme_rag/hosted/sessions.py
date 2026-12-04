"""Opaque server sessions for guest workspaces and verified company identities."""

import re
import secrets
from hashlib import sha256
from uuid import uuid4

from .access import Principal

SESSION_SECONDS = 7 * 24 * 60 * 60


def company_cookie(origin):
    return "__Host-gsme_company" if origin.startswith("https:") else "gsme_company"


def company_principal(store, tenant, token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    with store.connect() as db:
        row = db.execute("""SELECT subject FROM hosted_company_sessions
            WHERE tenant_id=%s AND token_sha256=%s AND expires_at>now()""",
            (tenant, sha256(token.encode()).hexdigest())).fetchone()
    return Principal(row["subject"]) if row else None


def create_company_session(store, tenant, principal):
    token = secrets.token_urlsafe(32)
    with store.connect() as db:
        db.execute("DELETE FROM hosted_company_sessions WHERE expires_at<=now()")
        db.execute("""INSERT INTO hosted_company_sessions(token_sha256,tenant_id,subject)
            VALUES (%s,%s,%s)""", (sha256(token.encode()).hexdigest(), tenant, principal.subject))
    return token


def delete_company_session(store, tenant, token):
    if token:
        with store.connect() as db:
            db.execute("DELETE FROM hosted_company_sessions WHERE tenant_id=%s AND token_sha256=%s",
                       (tenant, sha256(token.encode()).hexdigest()))


def browser_principal(store, tenant, token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    with store.connect() as db:
        row = db.execute("""SELECT subject FROM hosted_guest_sessions
            WHERE tenant_id=%s AND token_sha256=%s AND expires_at>now()""",
            (tenant, sha256(token.encode()).hexdigest())).fetchone()
    return Principal(row["subject"]) if row else None


def create_browser_session(store, tenant):
    token = secrets.token_urlsafe(32)
    with store.connect() as db:
        db.execute("""INSERT INTO hosted_guest_sessions(token_sha256,tenant_id,subject)
            VALUES (%s,%s,%s)""", (sha256(token.encode()).hexdigest(), tenant, "guest:" + uuid4().hex))
    return token
