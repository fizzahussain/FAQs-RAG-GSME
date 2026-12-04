"""Short-lived public website collector; the serving app owns publication."""

import json
import os
import time
from urllib.parse import urlsplit

import httpx

from .muse import MuseWebsite
from .transport import signature


def progress(stage, **values):
    print(json.dumps({"collector_stage":stage, **values}), flush=True)


class CollectorConfigurationError(ValueError):
    pass


def collect(website=None):
    website = website or MuseWebsite()
    evidence = {}
    for kind in ("full", "shared"):
        progress("fetching", kind=kind)
        snapshot = website.fetch(kind)
        evidence[kind] = {"payload": json.loads(snapshot.raw),
                          "rendered_rows": snapshot.rendered_rows}
        progress("collected", kind=kind, rows=len(snapshot.rows), quarantined_rows=len(snapshot.quarantined))
    return evidence


def run():
    progress("starting")
    endpoint = os.getenv("GSME_MUSE_INGEST_URL", "")
    if not endpoint and os.getenv("GSME_MUSE_BACKEND_HOSTPORT"):
        endpoint = "http://" + os.environ["GSME_MUSE_BACKEND_HOSTPORT"] + "/internal/muse/schedules"
    secret = os.getenv("GSME_MUSE_SYNC_SECRET", "")
    parsed = urlsplit(endpoint)
    if (parsed.scheme not in {"http","https"} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.path != "/internal/muse/schedules"):
        raise CollectorConfigurationError("Configure GSME_MUSE_BACKEND_HOSTPORT or GSME_MUSE_INGEST_URL for the existing web service")
    if len(secret) < 32:
        raise CollectorConfigurationError("Both services need the same GSME_MUSE_SYNC_SECRET with at least 32 characters")
    progress("configuration_ready")
    # The normal Muse page is public; this shared secret authenticates only the
    # collector-to-app transfer. It is never sent to the website or browser.
    evidence = collect()
    body = json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = int(time.time())
    headers = {"Content-Type": "application/json", "X-GSME-Source-Timestamp": str(timestamp),
               "X-GSME-Source-Signature": signature(secret, timestamp, body)}
    progress("publishing")
    with httpx.Client(timeout=90, follow_redirects=False) as client:
        response = client.post(endpoint, content=body, headers=headers)
    progress("publish_response", status=response.status_code)
    response.raise_for_status()
    summary = response.json()
    print(json.dumps({"status": "published", "sources": [
        {"kind": row["kind"], "rows": row["rows"], "quarantined_rows": row["quarantined_rows"],
         "changed": row["changed"]} for row in summary["sources"]]}, indent=2), flush=True)


def main():
    try:
        run()
    except CollectorConfigurationError as error:
        progress("failed", error_type=type(error).__name__, detail=str(error))
        raise SystemExit(1) from None
    except Exception as error:
        # Exception text/tracebacks may contain signed widget or internal URLs.
        progress("failed", error_type=type(error).__name__)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
