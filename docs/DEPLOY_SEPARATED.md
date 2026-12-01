# Separate public gateway, private evidence service, and source collector

This is an **opt-in** deployment. The existing `render.yaml` and local
single-process chatbot are unchanged. The new `render.separated.yaml` is for a
staged replacement, not an in-place migration of the current Render disk.

## Boundaries

| Process | Reachability | Holds | Does not hold |
| --- | --- | --- | --- |
| `gsme-muse-public` | Public HTTPS | UI files, private-service address, generated gateway secret | PostgreSQL, Qdrant, Cohere/Google credentials, source artifacts |
| `gsme-muse-core` | Render private network | Existing FastAPI application, DB/vector/provider credentials, persistent artifact disk | A public Render URL |
| `gsme-muse-schedule-collector-private` | Hourly cron, outbound only | Chromium, public Muse page snapshots, separate source-transfer secret | DB credentials, Qdrant, persistent disk |

The gateway serves the UI and forwards permitted API requests. It strips
caller-supplied proxy and forwarding headers, adds its generated private secret,
and streams uploads, SSE answers, documents, and cookies without rewriting
evidence. It never forwards `/internal/muse/schedules`. The private application
requires the gateway secret on browser routes; only health checks and the
separately signed collector route are exempt. All document ownership, review,
role, rate-limit, citation, and provider checks remain in the private app.

The collector still reads **public** Muse pages; no vendor download key or
private feed is configured. It transfers checked JSON over Render's private
network. The private app validates the signed body and stores verified rows in
PostgreSQL and raw evidence/version artifacts on its disk. The collector's
short-lived CPU and Chromium memory do not run on the serving instance.

## Stage and cut over on Render

1. Commit and publish this revision to `dev`. In Render, create a **new**
   Blueprint from `render.separated.yaml`; inspect its preview for one web,
   one private, and one cron service. The new names deliberately avoid
   modifying the existing `gsme-muse` service and disk. Plans and the extra
   service incur charges.
2. Set `GSME_HOSTED_ORIGIN` on both public and core services to the **new**
   gateway's exact HTTPS URL. The Blueprint supplies the core host:port and
   generates a shared gateway secret; never put that secret in Git or browser
   code. Verify that the public service has no DB, vector, model, or calendar
   credentials. Verify that the core is a `pserv`, not a public web service.
3. Set the core's PostgreSQL, Qdrant, Cohere and optional company-auth/Calendar
   settings. Approve external content separately for embeddings, reranking and
   answers as required. Enter `sync: false` values on the Render service's
   Environment page when updating an existing Blueprint. The cron's separate
   source secret and private core address are supplied by the Blueprint.
4. Do **not** point the new core at an old DB while leaving its originals on an
   inaccessible old disk. Restore PostgreSQL, Qdrant, and artifact files as a
   consistent set, or reingest/review/reindex documents into a fresh stack.
   Render disks are service-bound; this file does not copy the old library.
   Keep the old service and backups until all files, citations and vectors have
   passed access-controlled smoke tests in the new stack.
5. Check the public `/health/ready`, public FAQ and source opening, signed-in
   owner-only file isolation, upload/streaming, and schedule freshness. Run the
   cron once and compare Full/Shared row counts and quarantines with the public
   pages. Test an expired source and a failed core: no stale dates or invented
   answers should be served. Only then move a custom domain or user traffic.

The backend remains responsible for document ingestion and storage. This split
removes DB/provider **credentials** from the public process, but it is not a
complete defense against a compromised gateway: it can see active user tokens
and relay authorized requests. Keep HTTPS, source/role checks, rate limits,
audit logs, backups, secret rotation and least-privilege database accounts.
The current implementation uses one private app rather than a separate
read-only query service and independent document worker. Adding those would
require another access boundary and migration plan.

## Local split smoke test (PowerShell)

Keep Docker PostgreSQL/Qdrant running. Use the same random 32+-character value
in two terminals; do not commit or paste it into chat. The core reads the
existing `.env` for its normal settings. The gateway needs only the settings
shown below and can run without database/provider keys.

Core terminal:

```powershell
$env:GSME_PRIVATE_BACKEND_ONLY = 'yes'
$env:GSME_PRIVATE_GATEWAY_SECRET = 'REPLACE_WITH_SAME_RANDOM_32_PLUS_CHAR_SECRET'
$env:PORT = '10001'
.\.venv\Scripts\python.exe -m gsme_rag.hosted.deploy
```

Public terminal:

```powershell
$env:GSME_PRIVATE_BACKEND_HOSTPORT = '127.0.0.1:10001'
$env:GSME_PRIVATE_GATEWAY_SECRET = 'REPLACE_WITH_SAME_RANDOM_32_PLUS_CHAR_SECRET'
$env:GSME_HOSTED_ORIGIN = 'http://127.0.0.1:8020'
$env:PORT = '8020'
.\.venv\Scripts\python.exe -m gsme_rag.hosted.gateway
```

Use `http://127.0.0.1:8020`; direct `http://127.0.0.1:10001/api/config`
must return 403. Keep `GSME_MUSE_SYNC_MODE=inline` locally unless separately
running a collector. The private core's `/health/ready` is intentionally
reachable for platform health checks and does not reveal source contents.

Focused local tests: `python -m pytest -q tests/test_private_gateway.py`.
