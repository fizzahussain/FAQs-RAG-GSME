"""Short-lived public website collector; the serving app owns publication."""

import json
import os
import time

import httpx

from .muse import MuseWebsite
from .transport import signature


def collect(website=None):
    website = website or MuseWebsite()
    evidence = {}
    for kind in ("full", "shared"):
        snapshot = website.fetch(kind)
        evidence[kind] = {"payload": json.loads(snapshot.raw),
                          "rendered_rows": snapshot.rendered_rows}
    return evidence


def main():
    endpoint = os.getenv("GSME_MUSE_INGEST_URL", "")
    if not endpoint and os.getenv("GSME_MUSE_BACKEND_HOSTPORT"):
        endpoint = "http://" + os.environ["GSME_MUSE_BACKEND_HOSTPORT"] + "/internal/muse/schedules"
    secret = os.getenv("GSME_MUSE_SYNC_SECRET", "")
    if not endpoint.endswith("/internal/muse/schedules"):
        raise SystemExit("Configure GSME_MUSE_INGEST_URL with the internal schedule-ingest endpoint")
    # The normal Muse page is public; this shared secret authenticates only the
    # collector-to-app transfer. It is never sent to the website or browser.
    evidence = collect()
    body = json.dumps(evidence, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timestamp = int(time.time())
    headers = {"Content-Type": "application/json", "X-GSME-Source-Timestamp": str(timestamp),
               "X-GSME-Source-Signature": signature(secret, timestamp, body)}
    with httpx.Client(timeout=90, follow_redirects=False) as client:
        response = client.post(endpoint, content=body, headers=headers)
    response.raise_for_status()
    summary = response.json()
    print(json.dumps({"status": "published", "sources": [
        {"kind": row["kind"], "rows": row["rows"], "quarantined_rows": row["quarantined_rows"],
         "changed": row["changed"]} for row in summary["sources"]]}, indent=2))


if __name__ == "__main__":
    main()
