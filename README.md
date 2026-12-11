# GSME Muse

Local-first, source-grounded FAQ, manufacturing-document and tapeout-schedule assistant.

For the current handover, read the [0.23.2 release handover](docs/RELEASE_HANDOVER_0.23.2.md) and the [step-by-step setup and verification guide](docs/SETUP_AND_VERIFICATION_0.23.2.md). These distinguish implemented code from operator setup and live acceptance still required.

## Company release priorities (0.20.0)

The product combines source-cited FAQ/technical-document answers with exact tapeout records. Technical evidence retains source hashes, page attribution, version identity and review state. These are the focus rather than adding more frameworks or promising an answer without supporting evidence.

| Phase | Decision and release gate |
| --- | --- |
| 1: Hosting and access foundations | Full-service container, migrations, dependency readiness, persistent artifact disk, managed-Qdrant authentication and optional protected hosted admin are implemented. A real hosting deployment, company identity configuration and backup restoration still need operator verification. |
| 2: Evidence visibility | Admin page inventory distinguishes accepted/held/excluded evidence, explicit source-verification records, OCR-related warnings, missing page attribution and unavailable artifacts. Counts are not a completeness score. Source-review work and OCR execution instrumentation remain separate. |
| 3: Repeatable quality checks | CI runs unit and isolated PostgreSQL/Qdrant integration tests without provider secrets. Existing evaluation measures recall, rank, MRR, NDCG and latency. Relevance calibration still requires a reviewed tuning/held-out benchmark and a separately bounded live run. |
| Next: User feedback and inspection | Add answer feedback/failure dashboard, citation-region highlighting and schedule freshness/update comparisons. Extend query handling only against demonstrated failures. |

Feature decisions across the candidate lists:

- Keep PDF/Office/CSV/image ingestion, selective OCR, layout/table/font diagnostics, held visual evidence, page-aware structural chunking, optional semantic boundaries, conditional overlap, hashes and metadata. Benchmark chunking before changing defaults. Do not equate extraction with verified formulas or chart mappings.
- Keep dense + BM25 retrieval, reranking, top-K, selected-document/user scope, bounded context expansion/compression, citations, streaming and provider timeouts. Evaluate weighted fusion, more complex query rewriting and fast/advanced routes before adding their cost or complexity. Spelling assistance must never silently change technical identifiers, numbers or negation.
- Keep persistent document/chat history, explicit replacement/publication, unchanged-vector reuse and follow-ups. Changed documents are still reparsed; page-diff parsing and rolling conversation summaries are not implemented. Conversation search/export and collections are useful later when usage justifies them.
- Keep current Cohere search embeddings/Qdrant, PostgreSQL relational authority, optional Gemini answers and local Ollama recovery. Nomic is optional for semantic boundaries only. Fully local search needs a separate compatible index and evaluation. MiniLM, pgvector, Chroma, LCEL, Gradio, a new ORM or migration framework are not required replacements.
- Keep public FAQs separate from owner-only uploads and company identity; use Google Workspace when its configuration is available. Browser sessions are not employee identities. Hosted operator authentication is separate from user document access. Do not add a second password-registration system merely to match a technology checklist.
- Prioritize tests, monitoring, retention/backups and measured groundedness. Do not display relevance as a confidence percentage. Voice/Whisper, multilingual retrieval, model fine-tuning, graph/agentic RAG, MLflow and general calculators are optional future requirements, not essential release dependencies.

This release adds deployment/coverage/CI foundations and bounded document/schedule follow-ups. It does not constitute a completed production rollout or a newly measured provider-quality benchmark.

## Start locally (Windows PowerShell)

Use Python 3.11+ and Docker Desktop with Linux containers. From this directory:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade "pip>=26.2"
.\.venv\Scripts\python.exe -m pip install -e ".[storage,hosted,test]"
Copy-Item .env.example .env  # First setup only; never overwrite an existing .env.
docker compose -f compose.local.yaml up -d
.\.venv\Scripts\python.exe -m gsme_rag.hosted.app
```

Configure the local database URL/password and the required provider keys in your real `.env` before launching. Never commit it. The launcher applies additive database migrations.

- **Chatbot:** http://127.0.0.1:8020
- **Operator console:** run `.\.venv\Scripts\python.exe -m gsme_rag.storage.admin`, then open http://127.0.0.1:8010/admin
- **Operator source-search screen:** http://127.0.0.1:8010
- **Parsing-only preview:** `python -m gsme_rag.api.run` is a separate application, not the complete chatbot.

If a port is occupied, use the existing server or stop its original terminal before restarting. Do not start a second copy.

## Admin workspace

Open **http://127.0.0.1:8010/admin** after starting the operator console. Connect once using your local operator token; keep this service private.

- **Documents:** find a source by name, add a file, or click **Update** to preserve its logical identity. Version history and IDs are tucked away. Shared publication always needs explicit confirmation.
- **Source review:** starts with **Needs review**, not every accepted/excluded chunk. Filter by source page, compare the original PDF/image beside the text, select the displayed page/table passages and record one checked-source note for the group. A page shortcut selects only displayed pending passages, skips missing-link answers, and never approves unseen records.
- **Document coverage & extraction gaps:** inventories the entire version rather than only the current review page. It checks source/artifact hashes and lists pages with evidence, held passages, source-verification records and recorded warnings. Blank/decorative/missed pages are not automatically classified as failures; open their originals. OCR indicators are not a complete execution log. An explicit 5,000-page display bound applies.
- **Jobs & logs:** see recent parsing/indexing work, stored failure reasons and enrolled automatic retry times. Open a job's document without copying IDs. Failed local parsing can be retried separately; no embedding is authorized by refreshing jobs or retrying local parsing.
- **Test search:** inspect retrieved evidence and before/after reranking positions. Real provider requests still need explicit content permission; **Local demo** is clearly marked as synthetic.
- **Schedules:** inspect exact rows in a readable table, with the raw response available for provenance.

**FastAPI / Swagger:** use **API reference** in the sidebar, or open http://127.0.0.1:8010/docs. Protected API calls require the operator token in the `X-GSME-Token` header; the admin page supplies it after you connect. Office files need Word/Excel or a downloaded original because the browser has no native Office preview.

## What searches what?

**Chat** uses dense semantic vectors plus BM25 keyword search, rank fusion, Cohere reranking, and cited answers. Hosted chat explicitly enables hybrid retrieval. The legacy `GSME_HYBRID` flag controls other entry points; it does not turn hosted hybrid off. Default candidate/result limits are 30 and 5; source context can be added separately. Relevance scores are not correctness probabilities.

**Tapeout schedules** uses exact PostgreSQL records: Full/Shared kind, technology, exact flavor, milestone dates and calendar filters. No LLM invents a tapeout date. These are imported source snapshots, not live booking availability.

Document-chat follow-ups use at most three recent user questions (800 characters each) from the same owned chat and document scope. For example, ask `What is a fabless company?`, then `How is it different from an IDM?`. Topic context is appended locally to the question; there is no separate rewriting-model call. Previous generated answers are not reused as evidence. Each follow-up runs fresh retrieval, reranking and cited generation; expand **Question used for search** to inspect the context. Failed replies, changed source access, scope switches and incomplete topic chains require a standalone question. New standalone questions start a new topic; **New chat** resets conversation context.

Schedule mode keeps the last successful lookup's typed filters in the current browser tab. Start with `Show full schedules`, then refine with `Only 180nm`, `What about Shared?`, `And with flavor MS RF G`, or `After 2026-12-01`. A new date constraint replaces the previous date window; other filters remain visible under **Refined search**. `All technologies`, `All flavors`, `All dates` and `All statuses` clear individual filters. A standalone request such as `Show shared schedules` starts fresh. **Clear schedule filters**, **New chat**, account changes and page reloads clear the context. Clarifications do not replace it. Every lookup queries currently accessible source versions again; no previous rows or access rights are carried forward and no LLM is called. Schedule follow-ups are not saved in document-chat history.

Example schedule questions:

- `Show both schedules`
- `Show shared 180nm schedules with flavor MS RF G`
- `Show shared 28nm schedules flavor "HPC+ RF" between 2026-11-01 and 2026-12-31`
- `Show shared final deadlines before 2026-11-01`
- `Next 3 full tapeout dates`

Relative dates depend on the displayed as-of date and timezone (default Asia/Karachi). Select one milestone per date lookup. Conflicting or unsupported constraints request clarification.
Flavor names can be unquoted; quotes delimit names that contain filter keywords. Flavor matching remains exact and case-insensitive.
Schedule mode also accepts lookup wording such as `When is the next Shared Block run?`, `List the next three full shuttles`, and `Show shared runs for the 180-nanometre process`. Nearest/soonest/earliest use the next-date rule. This is bounded local parsing; unsupported constraints request clarification, and document chat does not automatically switch modes.

## Ingest and update documents

The chatbot **+** uploads a new owner-only document to its browser workspace. Parsing and approved-text indexing advance automatically. Wait for Ready to chat. Supported inputs: PDF, DOCX, PPTX, XLSX, CSV and images, up to the hosted upload limit of 20 MiB.

**A filename is not an identity.** Uploading the same filename through + is not a shared-library replacement.

To update a shared FAQ, PDF or schedule:

1. Open the authenticated local operator console and select the current document.
2. Click **Update selected document**. This preserves its logical document ID.
3. Choose the replacement file and ingest. Pick Full/Shared for a schedule CSV.
4. Check the extracted text/rows. Authorize external processing only when permitted.
5. Explicitly confirm and click **Publish shared version** for that exact current version.

New questions/rows in an updated source are included in its replacement snapshot. Removed rows stop appearing in current schedule search. Previous versions/originals remain for provenance. Identical content with the same document ID and extraction profile is a no-op; changed parser settings may require a new version.

There is no automatic folder watcher. Updates require submission. Shared publication is pinned to a version, so a temporary visibility gap can occur between promotion and explicit republication; this is not a zero-downtime deployment promise.

## Source fidelity and review

Ordinary clean text may be accepted by an automatic policy; that is **not human source verification**. OCR, inferred tables, damaged fonts, formulas and uncertain chart associations remain held until source-checked. Generic visual-gap placeholders are never embedded.

An HTTP 200 conversion or an indexed document does not prove complete PDF coverage. Inspect the original, normalized Markdown, warnings/diagnostics and held units in the operator console. Never approve everything just to make a status green.

Tesseract with English data is required for local OCR. Optional layout parsing:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[pdf]"
```

Use the actual `strategy_used` value: a native fallback is not a successful Docling validation.

## Models, storage and logs

- Document embeddings: Cohere `embed-v5.0-pro`; query embeddings: `embed-v5.0-fast`; default 1,024 dimensions.
- Reranking: configured Cohere reranker, required for generated document answers.
- Answers: configured Cohere Command or optional Gemini adapter; Ollama is an optional operational answer fallback. Changing the answer provider does not remove embedding/reranking dependencies.
- PostgreSQL owns versions, acceptance/reviews, schedules, jobs and chat history.
- Qdrant holds the derived vector/text index.
- `data/` holds originals, normalized artifacts and `logs/console.log`.

Use a reply's **Request details** and request ID to correlate server logs. Quota exhaustion is not repaired by retries, a new upload, or assumed account switching. Keep company-content permissions separate for embedding, reranking, answers and optional vision providers.

## Test and audit

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests
.\.venv\Scripts\python.exe -B tools/verify_hosted_ui.py --guest
.\.venv\Scripts\python.exe -B tools/verify_hosted_ui.py
.\.venv\Scripts\python.exe -B tools/verify_console_ui.py
.\.venv\Scripts\python.exe -m pip check
```

Database integration tests require `GSME_TEST_DATABASE_URL` pointing to a **separate database whose name starts with `gsme_rag_test`**, and `GSME_TEST_QDRANT_URL` pointing to a loopback Qdrant service. The test guards reject URL query strings so a production database cannot be enabled by a misleading parameter. Original-source tests also require their documented fixture paths; skipped tests are not passes. Browser tools use isolated synthetic fixtures, not a real provider-quality benchmark.

Live evaluations need explicit source approval, a bounded request budget and available provider quota. Keep source-specific reports under ignored `validation/`; do not publish confidential extracts. Unit tests, live ranking metrics, source-coverage checks and human/agent answer judgments are different forms of evidence.

## Security and demo limits

The standalone operator console remains loopback-only and token-authenticated. The managed deployment can explicitly enable a separate HTTPS operator gate; keep database services private. Hosted source authorization is checked before candidate retrieval, provider transmission and source opening. Office archive expansion is bounded before format parsing.

Public FAQs are intentionally guest-accessible. Browser uploads are owner-only through an opaque seven-day session, not a verified company identity. Clearing cookies loses access; it does not automatically erase server files. Google Workspace sign-in requires real company OAuth configuration.

## Managed deployment / Render

The Dockerfile now installs storage/hosted dependencies and local Tesseract, and starts `python -m gsme_rag.hosted.deploy`. The optional heavy Docling backend is not installed in this base image. The managed entry point runs additive migrations before serving and binds `0.0.0.0:$PORT` (default 10000). One worker shares the app's bounded background processing; this is not a horizontally scaled queue deployment.

For a Python-runtime deployment, build with `pip install ".[storage,hosted]"` and start with `python -m gsme_rag.hosted.deploy`; install Tesseract separately. The Docker runtime provides it already.

`render.yaml` describes a paid web service with a persistent disk at `/var/data`; it does not create an account, provision PostgreSQL/Qdrant or copy local data. Review its plan/storage before deploying. Supply `GSME_DATABASE_URL`, `GSME_QDRANT_URL`, optional `GSME_QDRANT_API_KEY` (HTTPS required), provider keys and each appropriate content permission. Use `GSME_DATA_DIR=/var/data/gsme`. Keep environment secrets in Render, not the repository. Set `GSME_HOSTED_ORIGIN` to the HTTPS site URL; if unset, Render's `RENDER_EXTERNAL_URL` is used. The hosted tenant and the workspace selected in the operator console must match.

- Chatbot: `/`; liveness: `/health/live`; dependency/schema/artifact-write readiness: `/health/ready`. These health probes never call an AI provider or report a searchable-library/answer-quality guarantee.
- Hosted administration is OFF by default. Set `GSME_HOSTED_ADMIN_ENABLED=yes` and a random `GSME_REVIEW_AUTH_TOKEN` of at least 32 characters for the backend operator boundary. The dedicated admin deployment uses individual Supabase sign-in and requires the company `admin` role; the operator token stays server-side. Configure `GSME_AUTHORIZED_REVIEWERS` with designated reviewer names for manual approval.
- The local console's loopback restriction is unchanged. The legacy parsing preview remains available with `python -m gsme_rag.api.run`.
- Local originals, relational data and vectors are not uploaded automatically. Migrate all three consistently or ingest sources into the new deployment. A cloud container cannot reach workstation services at `127.0.0.1`, including local Ollama.

Before company rollout, verify HTTPS/identity, provider capacity, operational alerts, retention and a restoration exercise. Back up PostgreSQL with its native backup mechanism and the source/artifact store as a consistent set; retain model/index configuration and either snapshot Qdrant with its supported mechanism or rebuild approved vectors. CI success is not a restoration test. No backup destination or retention policy is invented by the application.

Never commit real secrets, company originals, vectors or evaluation extracts. Do not delete `data/` or Docker volumes as repository cleanup. Keep personal demo/handover reports local.

## Company services and meetings (0.21.0)

In 0.23.2, requesters can explicitly attach a bounded snapshot of their current
chat questions and own earlier meeting requests to a booking for staff review.
The exact snapshot appears before submission; no AI answer or private source
text is copied. A short-lived PostgreSQL cache reuses answers across app
processes only for currently published public FAQ evidence. Retrieval and
reranking still run for each question, and source approval is rechecked.
See [Company accounts and data](docs/ACCOUNT_AND_DATA.md) for the privacy rules,
Supabase recheck setup, and read-only pgAdmin connection notes.

Schedule search corrects clear Full/Shared/Both spelling errors such as `feuel`
and displays its assumption. Query-only spelling also accepts an unambiguous
one-edit typo in a small FAQ/schedule vocabulary. Flavor identifiers, numbers,
dates, negation, acronyms and unknown constraints remain exact. This is not a
general spellchecker and does not alter imported tapeout records.

**Meetings & bookings** accepts visitor requests when
`GSME_GUEST_BOOKING_REQUESTS_ENABLED=yes` (the default). Visitors provide a name
and contact email, stored as unverified details for staff review. A separate,
opaque HttpOnly browser cookie owns only that visitor's requests; losing it loses
access to those requests. It grants no company membership, private-document
access or upload privileges. Rate limits apply per visitor and IP. No sign-in
email, account or invitation is sent for guest requests. Only signed-in staff
admins can approve or deny. Set the flag to `no` to require company sign-in.
Select a calendar, title and time, check availability,
then prepare a proposal. Click **Submit for staff approval**, or close Meetings
and reply `yes, let's do it` while that proposal is pending in the current tab.
The request becomes `pending_approval`; this does not create a Google event or
reserve the slot. Draft proposals expire after ten minutes. Submitted requests
remain reviewable until their start time (approval needs at least two minutes).

A separate signed-in staff administrator opens **Meetings > Company
administration > Meeting requests awaiting staff review** and selects **Approve**
or **Deny**. The current server-owned `admin` role designates staff approvers;
ordinary members and viewers cannot review requests. An administrator cannot
approve or deny their own request, so configure at least one other trusted admin
if administrators also request meetings. Use the existing company role controls
or bootstrap subject setting; do not promote ordinary booking users to admin.
The requester and reviewer never gain access to each other's private documents.

Approval rechecks local conflicts and Google availability, records the reviewer
and time, then creates/reconciles the Google event. Only a verified Google event
response marks the booking `confirmed`. Denial records `denied` and creates no
event. A failed or uncertain Google write remains `creating`; staff can use
**Check / finish approved booking** to reconcile the same event ID. Denial cannot
replace cancellation once an event write may have occurred. Requesters can cancel
their own pending requests or confirmed bookings through My bookings.
Migration 017 adds review states and reviewer fields; migration 018 adds optional
requester contact fields. Both preserve old bookings.

No event is created by retrieval or generated answer text. A meeting is not a
reservation of foundry capacity. Start/end use the browser's timezone, are sent
with UTC offsets and display in that timezone. Bookings support 5-minute to
8-hour durations within the next year.

The read API is `/api/calendar/*`; mutations use `/api/bookings/*` and require
explicit confirmation. These are distinct routes/modules in the same Render
service. A company member can list and cancel their own bookings and recover a
pending request. A stable provider event ID and durable `creating` state
allow retries after a lost provider response. PostgreSQL resource locks serialize
application bookings. Google Calendar does not offer an atomic check-and-book
operation: a person writing directly to that calendar can race our check. Use a
dedicated calendar with limited writers. `creating`/`cancelling` records hold their
slot on uncertain outcomes until reconciliation/cancellation succeeds. The list
shows locally recorded status; it is not a background sync of external edits.

Roles are server-owned and checked on each signed-in request. `viewer` can search
and check availability; `member` can also upload/manage their own documents and
request/cancel their own meetings; `admin` can additionally approve/deny other
users' meeting requests, configure calendars and assign roles. `disabled` revokes
signed-in access immediately. Public FAQs remain public when guest access is
enabled. Administrators do not acquire access to other users' private sources or
chats. Verified self-signups are regular members. Bootstrap the designated owner
with the exact Supabase UID in `GSME_COMPANY_ADMIN_SUBJECTS`; only that owner can
grant additional admin roles. Email domains never grant admin. `/api/access/me`
reports the current subject and whether it may grant Admin. Self-demotion remains
blocked. The operator console has a separate operational gate.

### Supabase on Render

For the recommended deployment with **Supabase Auth for company sign-in** and
**Render PostgreSQL for application records**, see [Company accounts and data](docs/ACCOUNT_AND_DATA.md).

Supabase PostgreSQL is supported through the existing `GSME_DATABASE_URL` setting;
do not create a second copy of the relational data. In Supabase → Connect, obtain
the direct PostgreSQL URL, or its **session** pooler URL when IPv4 is needed. Add
`sslmode=require`. Connect as the table owner; migrations and the backend need
owner access. Transaction pooling is not supported for this setup. The app runs
its migrations at startup. Migration 013 enables RLS on backend-only tables;
neither Supabase `anon` nor `authenticated` browser roles receive policies.
Application owners retain private-document checks in the backend. Existing
databases must be migrated/backed up before switching endpoints; changing a URL
does not transfer documents, vectors or files. Qdrant and the Render artifact
disk continue to serve their existing roles.

For Supabase sign-in, keep the existing `GSME_SUPABASE_URL` and
`GSME_SUPABASE_PUBLISHABLE_KEY`. Enable public email sign-up and email confirmation
in Supabase Authentication. The app accepts any verified email; an email domain
does not grant admin access. Configure custom SMTP for email delivery to arbitrary
personal and company addresses. In Authentication > URL Configuration set:

- Site URL: `https://gsme-muse.onrender.com/`
- Redirect URLs: `https://gsme-muse.onrender.com/api/auth/callback` (exact match).
- For local testing, also allow `http://127.0.0.1:8020/api/auth/callback` and use
  that exact origin in local `GSME_HOSTED_ORIGIN`. Request and open the link using
  the same browser, browser profile and application origin.

Before the first sign-in, create the designated initial administrator in Supabase
Auth, copy that account's **User UID** from Authentication > Users, and set
`GSME_COMPANY_ADMIN_SUBJECTS=supabase:<that-UUID>` on Render and locally. Anyone
else can register by verifying their email link and is provisioned as an ordinary
`member`. Only an existing administrator can assign `admin` in Meetings > Company
administration. A GSME address does not gain extra privileges from its domain.
Admins can change any verified account to `viewer`, `member`, `admin` or `disabled`;
an explicit `disabled` entry revokes app access and overrides bootstrap access.

New users submit email and password to `POST /api/auth/signup`. The backend calls
Supabase `/auth/v1/signup` with an S256 PKCE challenge and a fixed callback URL.
The confirmation email must link to `/api/auth/callback` with `token_hash` and
`type=email`; that route verifies the hash through Supabase `/auth/v1/verify`.
The callback then rechecks the returned access token at `/auth/v1/user` before
creating an app session. Existing PKCE links with a `code` remain supported and
are exchanged with the verifier at `/auth/v1/token?grant_type=pkce`. The
passwordless `/api/auth/link` route now only signs in existing accounts
(`create_user=false`). Recovery links use `type=recovery`; resend confirmation
uses `/auth/v1/resend`. The callback provisions `member` idempotently unless an
existing role or exact bootstrap administrator UID applies. Browser email and
user metadata never grant admin access. See the setup guide for the required
Supabase email-template links; the app cannot read or alter dashboard templates.

The app then issues a random, HttpOnly session cookie (Secure and host-only on
HTTPS) with a fixed seven-day lifetime. Only its SHA-256 digest, tenant, verified
subject and expiration are stored in the existing PostgreSQL service. Additive
migration 016 creates a separate RLS-protected company-session table because the
existing guest table only accepts unique `guest:` subjects. It changes no guest
sessions, documents, evidence or infrastructure. Startup already runs migrations.
Supabase access/refresh tokens are discarded after login and never enter browser
storage. Company roles are checked on every request, so changing a company role
to `disabled` immediately revokes access. Disable users in the app's company roles
to revoke these application sessions; Supabase-only account changes do not revoke
an already issued app session before its seven-day expiry. Reloads retain the
session. Logout deletes the server session and cookie. Writes require the exact
Origin and browser session header. Local/Render launchers disable raw Uvicorn
access logs to avoid recording callback codes; structured app logs contain route
names and status codes without URL queries, emails or tokens.

The previous app expected a numeric code while Supabase sent a magic link; it
had no callback/session handling. Its adapter also translated Supabase HTTP 429
into generic HTTP 503. New HTTP 429 responses retain a bounded `Retry-After`;
provider failures/missing configuration return safe 503 messages. Log events
`auth.supabase.response` identify the upstream status/operation without credentials.
Unexpected API redirects are errors; the email verification endpoint's redirect
is normal. Invalid, expired, replayed or wrong-browser callbacks produce a useful
message and clear the verifier. Legacy invitation/implicit fragments are cleared
without accepting their tokens; request a fresh link through Company Sign In.
The original incident's exact 503 cannot be proven without its historical logs:
rate limits, missing configuration, network/provider failures and invalid upstream
JSON all had generic handling. A 401 from `/api/access/me` before login is normal;
readiness health does not check authentication or email delivery.

**Default email delivery limitation:** Supabase restricts its built-in email
service to organization team addresses and currently two messages per hour across
the project. An Auth invitation alone does not make an address an organization
team member. Check delivery eligibility for `fizza.hussain@gsme.com`; the app cannot
bypass that provider restriction. Do not grant organization privileges merely to
serve arbitrary workspace users. Without SMTP, this flow is usable for eligible
team addresses within the built-in limits, not unrestricted company email delivery.
Sources: [Supabase SMTP](https://supabase.com/docs/guides/auth/auth-smtp),
[redirects](https://supabase.com/docs/guides/auth/redirect-urls), and
[PKCE](https://supabase.com/docs/guides/auth/sessions/pkce-flow).

No JavaScript Supabase SDK is needed: the existing Python adapter implements the
same documented Auth REST flow and keeps credentials out of JavaScript. When
Supabase is configured it remains the active sign-in provider. Existing
Google-owned uploads retain their original owner; emails never reassign ownership.
No Supabase service-role key is required.

### Connect Google Calendar

1. Create a dedicated organizer account/calendar. Enable Calendar API in a Google
   Cloud project. Configure its OAuth consent screen and add the organizer as a
   test user if the project is in testing. Create a **Desktop app** OAuth client.
2. Set `GSME_CALENDAR_CLIENT_ID` and `GSME_CALENDAR_CLIENT_SECRET` locally. Run
   `python -m gsme_rag.hosted.calendar_oauth`, sign in as the organizer and approve
   calendar-event and free/busy access. The helper saves a refresh token under
   ignored `data/`, refusing to overwrite an existing credential. Do not commit it.
3. Locally use `GSME_CALENDAR_REFRESH_TOKEN_FILE`; on Render set the secret
   `GSME_CALENDAR_REFRESH_TOKEN` to the saved token and configure the same client
   ID/secret. Refresh tokens from Google's external testing mode may expire and
   require reconnection; configure the consent screen for the real deployment.
4. Bootstrap the administrator using the Supabase User UID as described above,
   sign in to Muse, and open Meetings → Company administration and
   add the dedicated calendar ID (Calendar settings → Integrate calendar), a name
   and timezone. The organizer must have access to it. Availability will fail
   closed if the ID or access is wrong.
5. In a dedicated test calendar, submit a future synthetic meeting request.
   Sign in as a different staff admin and approve it, then verify it in Google
   Calendar. Retry approval, test denial on another request, attempt an overlap
   from a second requester, then cancel the approved booking. These live checks need configured credentials; automated tests
   use a synthetic calendar and never create Google events or send invitations.

Read-only connectivity check (no emails or event writes):

```powershell
cd "D:\Desktop\GSME\RAG CODE"
.\.venv\Scripts\python.exe tools/check_company_integrations.py
.\.venv\Scripts\python.exe tools/check_company_integrations.py --calendar-id "YOUR_DEDICATED_CALENDAR_ID"
```

On 2026-12-04 the existing local refresh-token file and matching local OAuth
credentials successfully refreshed a Google access token and queried primary
calendar free/busy. Do not overwrite this working credential or rerun consent
unless choosing a different organizer/client or reconnecting a rejected token.
A successful refresh does not identify the Cloud client's application type or
prove which account/calendar the operator intended. Confirm the client is Desktop
in Google Cloud and that the signed-in organizer is the intended account. If a
new client/organizer is required, preserve the existing token file privately,
configure the matching ID/secret locally, then run the existing local-only OAuth
helper. Never run interactive OAuth on Render or paste credentials into chat.

For Render, privately copy the existing local `GSME_CALENDAR_CLIENT_ID`,
`GSME_CALENDAR_CLIENT_SECRET` and the token file contents into the corresponding
`GSME_CALENDAR_REFRESH_TOKEN` secret. `GSME_CALENDAR_REFRESH_TOKEN_FILE` is only a
local alternative; Render must not point at a Windows path. These credentials
must all belong to the same OAuth client. No Calendar ID/timezone environment
variables exist: add them as a booking resource in company administration, using
the explicit Calendar settings > Integrate calendar ID (not `primary`) and
`Asia/Karachi`. Set that timezone on the dedicated Google calendar too.

An alternative server-to-server authentication mode is available with
`GSME_CALENDAR_SERVICE_ACCOUNT_FILE`. When set, the app loads that Google service
account JSON file, requests only the Calendar `events` and `freebusy` scopes,
refreshes credentials with `google-auth`, and reuses the cached credential until
near expiry. This setting takes precedence over OAuth; a configured but invalid
file fails closed rather than changing identity. For this mode, share an
existing, user-owned booking calendar with the service account email as **Make
changes to events**. The code does not create calendars or impersonate Workspace
users. Locally, keep the key outside Git and point the setting at it. On Render,
upload it as a service Secret File and use its `/etc/secrets/<filename>` path;
never put JSON contents in `render.yaml` or an ordinary env var. The integration
check reports the selected mode and runs only a free/busy query. Detailed steps
and the Workspace-policy limitation are in
[`docs/SETUP_AND_VERIFICATION_0.23.2.md`](docs/SETUP_AND_VERIFICATION_0.23.2.md).

Deploy the reviewed `dev` changes through the existing single-service Render
Blueprint after setting the administrator subject and Supabase callback URL.
Keep `GSME_HOSTED_ORIGIN=https://gsme-muse.onrender.com` (no trailing slash), the
existing tenant, database, Qdrant, disk and hourly collector settings. No new
infrastructure service or switch to `render.separated.yaml` is needed. Startup
applies migration 016. Confirm readiness, request **one** fresh sign-in link and
verify sign-in, reload and logout. Then configure the dedicated booking resource
and perform the synthetic booking/conflict/cancellation checks above. Local
changes and mocked tests do not establish that production sign-in works.

The 2026-12-04 read-only production probe returned HTTP 200 with PostgreSQL,
Qdrant and files healthy. Supabase's public settings endpoint reported email
login enabled and `disable_signup=false`. The probe sent no email and created no event. Dedicated calendar identity,
Render credential parity, deployment, real email sign-in and real event creation
remain rollout checks. The local test suite uses mocked provider responses;
real PostgreSQL tests require an isolated test database and are skipped otherwise.

Implementation validation on 2026-12-04: with `GSME_TEST_BROWSER=yes`,
`python -m pytest -q` completed with **445 passed, 66 skipped, 151 subtests passed**
and two dependency deprecation warnings. This includes the synthetic Edge sign-in,
reload, booking submission, staff approval/denial and logout test. Skips include tests requiring isolated services
or unavailable fixtures; this is not live RAG/upload or production sign-in proof.
Focused Ruff checks pass with FastAPI's existing dependency-default pattern
excluded (`--ignore B008`); `git diff --check` passes. Render and Supabase plugins
are disabled by the workspace administrator, so dashboard changes and deployment
were not performed through those integrations.

Event creation currently makes a private organizer-calendar entry. Attendee
invitation emails, Google Meet links, recurring meetings, email notifications and
foundry-capacity reservations are not implemented. The calendar adapter is
independent of retrieval and can be replaced without rebuilding document vectors.
Booking lifecycle tests run with `python -m unittest tests.test_company_bookings`;
real SQL/concurrency cases require an isolated `GSME_TEST_DATABASE_URL` whose
database name begins `gsme_rag_test`. The example environment's final block lists
the new settings. No Google/Supabase account is provisioned by deploying this code.

### 0.22.0: authoritative public schedule updates

Muse's Full and Shared schedule pages use a dynamic Wix/Google Sheets widget,
not ordinary HTML tables. The optional `websync` extra installs Playwright;
run `python -m playwright install chromium` locally (or set
`GSME_MUSE_BROWSER_CHANNEL=msedge` for an installed Edge). The optional
schedule-collector Docker image includes Chromium; the serving image does not.
Enable `GSME_MUSE_SYNC_ENABLED=yes` only where the collector has sufficient
memory. Migration 014 creates source/check history.

The hosted worker checks both sources daily. Schedule queries enforce the
freshness window (`GSME_MUSE_MAX_AGE_SECONDS=900` by default, `0` to recheck every
lookup). First load / stale checks can take roughly a minute. A failed required
refresh returns an explicit unavailable result, never silently stale dates.
Live mode excludes older manually uploaded CSVs from authoritative answers.
Both website tables publish atomically into the shared library; unchanged data
reuses its version. Raw JSON, original CSV, source URL, hashes, quarantined
cells and previous versions are retained. Every payload cell must match the
fully traversed rendered table. Invalid rows are withheld with an explicit
incompleteness warning; no date values are repaired by guessing. A row-count
drop over 25% requires operator inspection and the CLI's `--accept-large-change`
option, which does not override invalid-cell checks.

Run `python -m gsme_rag.schedules.sync` for an immediate check. Signed-in company
administrators can inspect/refresh sources in Meetings → Company administration.
Those integrations remain separate from the private operator console. The source
URLs are the public Muse Full/Shared tapeout schedule pages; this integration does
not scrape private portals or infer booking capacity from published dates.

This release also adds bounded spelling assistance (with disclosed assumptions)
and English calendar-date parsing. Quoted flavors, identifiers, numbers, URLs
and negations are not silently rewritten. Automated test success is not a claim
of perfect retrieval, live Google booking verification, or production readiness
without database, identity, provider and deployment acceptance checks.

Fresh-database validation also corrected an unmatched parenthesis in migration
`010_auto_accept_clean_paragraphs.sql`; existing installation data is not reset.
Source-pinned evaluation now carries the hosted comparison-context interface,
including current-approval and source-version checks. Contextual siblings remain
distinct from vector hits and do not receive invented rerank scores.

### 0.23.1: PDF evidence-fidelity audit

Parser profile `0.18.3` distinguishes this revision when the same PDF is
reingested. Repeated full-page slide art with independent selectable prose no
longer creates a visual gap on every page; unique figures still do. Stray glyphs
inside raster charts no longer suppress review-marked image OCR. Broken
punctuation-only PDF text cannot be automatically accepted. The operator's PDF
preview now hashes and renders one byte snapshot, avoiding Windows file locks.
Short label-only visual slides are held for review; an independent prose
sentence beside a figure can still be used without trusting the figure.
The audit command uses source-hash directories so same-named stored originals
cannot overwrite one another. These changes do not automatically republish or
re-embed existing documents; source review and indexing are separate steps.
Migration `015_reconcile_clean_text_policy.sql` reapplies the v2 clean-text
approval constraint/function for databases whose migration ledger recorded v2
but whose live schema still enforced v1. It changes no review decisions or
evidence rows and is safe on an already-correct v2 schema.

### 0.23.0: separate public-source collection from chat serving

The local default remains `GSME_MUSE_SYNC_MODE=inline`. For Render, the Blueprint
defines an hourly UTC `gsme-muse-schedule-collector` cron service with its own
Chromium image and a persistent `gsme-muse` web service without Chromium. The
collector opens only the two public Muse schedule pages, captures each widget's
JSON and every rendered table cell, and sends the evidence over Render's private
network. A shared 32+-character secret signs the exact JSON body and timestamp;
the app rejects altered/expired requests, revalidates both sources, and publishes
them atomically. Cron has no persistent disk; the app stores raw evidence and
version history on its mounted disk and in PostgreSQL. No website username,
vendor download key, screenshots or OCR are used for this source.

In external mode, chat requests never start Chromium. `GSME_MUSE_MAX_AGE_SECONDS`
limits how old a successful website check may be; the Blueprint uses 7200 seconds
for an hourly collector. If the collector fails or rows are invalid, schedule
answers fail closed rather than returning old dates. The UI reports the source
check time. This is a checked snapshot, not a real-time website transaction:
changes made between hourly checks cannot be seen until the next successful run.
The two visibly invalid 22nm source dates remain quarantined. The user-proposed
`03/17/2027` appears only as an unverified correction in their review metadata;
the original `03/17/0206` remains in raw evidence and neither row enters
trusted schedule search until Muse confirms the corrected value.

The collector is a separate short-lived compute service, but the current public
FastAPI app still owns the database connection and document-ingestion worker.
This is **not** a separate zero-credential public gateway and private backend.
Use the existing server-side owner/role checks and keep database credentials out
of browser JavaScript. A compromised web-server process could still access its
configured database. A fully isolated gateway/private-API deployment would add
an always-on service and needs a separate security/cost review.

The Blueprint keeps `dev` as its deployment branch. Add a fresh release to `dev`
only after tests and review. Applying the updated Blueprint creates a paid cron
resource; do not sync it merely to test a local code change. Existing Blueprint
services need the new `sync:false` Supabase/Calendar variables and the optional
`GSME_HOSTED_ADMIN_ENABLED` setting entered in Render's Environment page. Keep
hosted administration off until its separate strong token and reviewer list are
configured. This release does not provision those accounts,
perform a live Google booking, or guarantee 100% answer accuracy.

Run ordinary synthetic tests without loading the production `.env` into the test
process. For opt-in isolated PostgreSQL/Qdrant tests, use a database named
`gsme_rag_test...`, a local loopback Qdrant endpoint, and set
`GSME_MUSE_SYNC_ENABLED=no` so hosted API fixtures do not call the live website.
Live website checks use `MuseWebsite.fetch()` separately and never publish by
themselves.

### Evidence sufficiency tuning

A single direct source passage is sufficient to answer a supported fact. The
answer prompt no longer requires evidence for every part of a multi-part question
before answering any part; it asks for supported parts and explicit limits on
missing details. Exact citations, source authorization/currentness, numeric/URL
checks, and the guards against unsupported comparisons remain enforced.

For basic semiconductor three-stage questions and fabless/IDM comparisons,
existing verbatim source-extraction recovery now also handles a model's
`insufficient_evidence` response. It uses only the explicit source statements;
extra constraints, missing definitions, or conflicting/unreviewed stage lists
still prevent recovery. It never asks a second model to override a refusal.
The bounded prompt budget increases from 6,000 to 6,600 bytes so the additional
sufficiency instructions do not displace previously supported intact passages.

`GSME_MIN_RERANK_SCORE` is unset in the local configuration: there is no numeric
retrieval cutoff to lower there. This change tunes the answer sufficiency rule,
not an invented calibrated score. No production Render threshold was inspected
or changed. Synthetic positive/negative regression tests check the new behavior;
they do not establish a measured improvement on real company questions. Existing
threshold-sweep tools remain available for numerical tuning when scored examples
of missed answers and appropriate refusals are available.

### Render collector and hosted-provider troubleshooting

The web service deliberately refuses to answer dates when the authoritative Muse
source has not been checked within the configured freshness window. Do not bypass
this by marking old snapshots fresh. The hourly collector must build and complete
at least one successful publication to restore live schedule answers.

For `gsme-muse-schedule-collector`, inspect the failed deployment's **Build logs**
on its Deploys page. A filtered service Logs view saying "No logs to show" does
not establish why an image build failed. After a successful build, use **Runs >
Trigger Run** and inspect that run's output. Render documents build and run
history separately: https://render.com/docs/cronjobs . Ensure the existing job is
Cron/Docker on `dev`, repository root as its build context, and
`Dockerfile.schedule` as its Dockerfile. Leave its Docker command unset so its
existing collector CMD runs. Do not recreate the database/disk/web service.

The collector needs `GSME_MUSE_BACKEND_HOSTPORT` from the web service's private
hostport (or the existing explicit `GSME_MUSE_INGEST_URL`) and the same
`GSME_MUSE_SYNC_SECRET` environment group as the web app. Both services stay in
the same region. Missing configuration now fails before browser launch with a
safe explanation. Run logs flush stages `starting`, `configuration_ready`,
`fetching`, `collected`, `publishing`, `publish_response` and `failed` without
credentials or signed URLs. The Dockerfile splits dependency and Chromium
installation steps and smoke-tests imports/browser launch; CI now builds that
collector image too. The reproduced build failure was Playwright's bundled Node
missing `libatomic.so.1`, before its browser dependency installer could start.
The image installs Debian's `libatomic1` before invoking Playwright. After
deploying this fix, a successful collector publication is still required to
restore fresh schedule answers.

For `gsme-muse`, set `GSME_LOCAL_OUTAGE_FALLBACK=no`. The Blueprint sets this value,
and Render defaults to no when the variable is absent. This governs both local
retrieval reranking and answer generation. Starting Ollama on a laptop cannot
repair a deployed container's loopback address. With local fallback disabled,
provider quota/rate-limit/credential errors remain visible rather than being
replaced by an unreachable Ollama error. Check the hosted provider using the
reported request ID; disabling fallback does not replenish provider quota.
Local development retains optional Ollama recovery.

Anyone can register with a verified email; new accounts receive `member` access.
The designated owner is configured by exact Auth UID in
`GSME_COMPANY_ADMIN_SUBJECTS` and is the only role allowed to grant additional
`admin` roles. Other admins can manage ordinary roles but cannot promote another
admin. This app role is separate from Supabase organization dashboard roles.
Configure custom SMTP for reliable signup and sign-in email delivery beyond
Supabase's limited built-in sender. A user can set a password after verifying an
email link, then sign in without requesting a link every time. Optional Google
sign-in remains a separate, domain-restricted integration and is not required for
email registration.

### Hosted Gemini answer fallback

Keep `GSME_ANSWER_PROVIDER=cohere` and set `GSME_ANSWER_FALLBACK_PROVIDER=gemini`,
`GEMINI_API_KEY`, and `GSME_GEMINI_MODEL` to an available generate-content model.
Enable `GSME_GEMINI_CONTENT_APPROVED=yes` only when company content may be sent to
Google; the existing external/answer content approvals remain required. Keep
`GSME_LOCAL_OUTAGE_FALLBACK=no` on Render. Save these settings on the existing web
service and redeploy. Keys in a workstation `.env` are not deployed to Render.
The Gemini fallback runs only after an operational primary answer-provider
failure. Insufficient evidence or invalid output never triggers model switching.
With the Gemini fallback enabled, hosted retrieval also recovers from Cohere
query-embedding/reranking outages. It queries the existing authorized lexical
index and uses Gemini for relevance ranking, then Gemini for the answer. This
requires `GSME_RERANK_CONTENT_APPROVED=yes` as well. It does not substitute Gemini
vectors into the Cohere collection. Lexical recovery can miss semantic matches;
fallback relevance scores are not calibrated to Cohere scores, so an explicit
Cohere minimum score still blocks recovery instead of silently relaxing the gate.
New document embedding/indexing still requires working Cohere quota.

If Meetings has no calendar/time controls, an administrator must register a
booking resource: sign in, open Admin portal > Calendar setup > Add or update a booking
calendar, enter its name, dedicated Calendar ID and timezone, then Save calendar.
OAuth credentials enable the provider but do not register a booking resource.
Guests can then submit requests for staff approval.

### Company admin portal and meeting requests

The company administration portal is served at `/admin` by the existing
`gsme-muse` web service; deploy the latest `dev` commit normally. It uses the
same verified company session as chat. The page shell contains no private data;
all calendar, membership and approval APIs continue enforcing the Admin role.
Calendar setup, approvals, staff access and service status live here, separately
from the customer booking form. No new Render service, database or disk is needed.

Sign in on the chat page, then select Admin portal. Bootstrap administrators still
use exact subjects in `GSME_COMPANY_ADMIN_SUBJECTS`; an existing administrator can
assign other registered accounts through Team access using a Supabase User UID.
An empty explicit-member list does not remove bootstrap admin access. An admin
cannot change their own access or approve their own meeting requests.

Register the organizer's dedicated Calendar ID under Calendar setup. Existing
OAuth credentials remain in Render environment variables; no credentials belong
in the portal. A configured provider is not proof that the calendar is saved or
that Google will accept an event; availability and approval verify Google responses.

Visitors choose a time, review a persisted draft, then explicitly submit it for
staff approval. Drafts expire after ten minutes; submitted requests remain in the
request list. Refresh status reloads persisted requests without clearing the form.
A permission-denied response no longer clears the signed-in view. Browser-owned
guest requests and company-account requests are distinct; signing in changes which
request list is displayed. No anonymous-to-company ownership transfer is inferred.

The existing advanced document operator console stays at `/operator/admin`, enabled
by `GSME_HOSTED_ADMIN_ENABLED=yes`. On the dedicated admin deployment, individual
Supabase sign-in and the company `admin` role protect it; the gateway injects the
server-owned operator credential only when calling the private backend. The company
portal and document tools share that administrator session.
Do not deploy the local console as an unprotected public service or move to the
optional separated Blueprint. The current services remain web app + hourly collector,
existing PostgreSQL + external Qdrant + web-service disk mounted at `/var/data`.

### Remembered company sign-in and passwords

The sidebar account badge distinguishes guest browsing from company sign-in.
Company sessions are opaque HttpOnly Secure cookies backed by PostgreSQL and
last seven days, including page refreshes and application restarts. `/api/auth/session`
checks the current session explicitly. A failed operation alone no longer resets
company identity: the browser verifies the company session before clearing its UI.
Use the same HTTPS hostname/browser and allow first-party cookies. Google browser
credentials remain separate from this Supabase session flow.

Supabase users sign up with a chosen password and confirm their email, then can
sign in with that password. Existing passwordless users can request a sign-in or
password recovery email and open Account & password > Set or reset a password
within five minutes. Supabase owns password verification/storage;
the application neither stores nor logs passwords. A verified Supabase access
token is kept in a bounded server-memory cache, usable for five minutes and bound to the
new opaque application session, for a single password setup attempt. Restarting
the server invalidates this temporary setup proof but preserves the seven-day
application session. Setup enforces company membership and same-origin writes.
If the proof expired or the server restarted, request another recovery link.
Forgotten passwords use the recovery email flow; public sign-up is enabled when
configured in Supabase. Password sign-in does not send an email per login.
Supabase may apply project-specific password policy or recent-login requirements.

Gemini recovery status now names Gemini, not Ollama. Safe diagnostics distinguish
HTTP quota/credentials/model/configuration errors, timeouts and incomplete output
without logging provider bodies or document text. Reranking uses low thinking on
Gemini 3/4 and an 8192-token output budget; it still rejects incomplete or invalid
rankings. The request ID and `rerank.gemini.failed` reason identify the actual
provider failure; a generic `retrieval.rerank.failed` event alone cannot establish it.

### Separate deployment of the original admin console

Use `render.admin.yaml` for the new admin deployment. This is additive: it adds
only `gsme-muse-admin`; it does not move or recreate the existing disk, PostgreSQL,
Qdrant, main web service or schedule collector. `Dockerfile.admin` packages a small
admin gateway. The image packages the original console and its new operation tabs for independent
UI deployments. Its APIs remain on the existing backend so both sites operate on
the same stored data.
New Meetings, Calendar, Team access and Service status tabs embed the company
operations module inside the original console. Existing document processing and
source review remain available. Local 8010 users can open the 8020 operations
module in a new tab; the local operator boundary remains loopback-only.

Deployment sequence (requires Render dashboard access):

1. Deploy the latest `dev` commit to the existing `gsme-muse` service first.
2. On that service, add `GSME_ADMIN_GATEWAY_SECRET` with a fresh random value of
   at least 32 characters. Keep `GSME_HOSTED_ADMIN_ENABLED=yes` and the existing
   `GSME_REVIEW_AUTH_TOKEN`; do not rotate it merely for this deployment.
3. Create a new Blueprint using `render.admin.yaml` on `dev`, in the same workspace
   and region as `gsme-muse`. It references that existing service for private
   hostport and environment settings. Do not use `render.separated.yaml`.
4. Add the new admin service's exact HTTPS URL as `GSME_ADMIN_ORIGIN` on the
   existing `gsme-muse` service and redeploy it. The new service derives its own
   origin from `RENDER_EXTERNAL_URL`. Only set the core's admin origin after the
   new service is created, to avoid redirecting users to an unavailable address.
5. In Supabase Auth URL Configuration, add the exact new admin callback URL
   `<admin HTTPS URL>/api/auth/callback` to the redirect allowlist. Preserve the
   main site's existing callback and Site URL.
6. Open the new admin URL and sign in with your individual company Admin account.
   The Blueprint uses Supabase sign-in and checks the account's company admin role
   before opening operator tools. Password sign-in is supported. Cookies are
   intentionally scoped separately to the two hosts. Another administrator must
   still review your own requests.

The gateway validates its public host and the browser Origin, checks the Supabase
company Admin role, injects the operator credential only on its private backend
request, and streams responses
from one fixed private backend. Company APIs never receive Basic operator auth
as a company identity: they still require the verified company cookie and role.
The backend only accepts the separate callback origin when the configured gateway
secret matches. Once enabled, the main `/admin` redirects to the new admin URL,
and direct remote `/operator/` access is rejected unless it comes through the
trusted admin gateway. The original `/operator/docs` API reference is available
on the new admin host. Do not put secrets in browser JavaScript or this YAML.

Meeting requests now submit directly from the form with one explicit action.
The server checks availability and preserves idempotency before marking the
request pending approval. Requesters can include an optional note for staff;
the note is stored with the request and shown in the staff review queue. The
optional Check availability action stays in the same form. Approval/denial alerts appear in-app and request status polls every
30 seconds while the page is visible; the request list is durable in PostgreSQL.
Recent update text is cleared on sign-out. A closed page does not receive push
notifications, and email delivery is not configured. No attendee invitation or
Google Meet link is implied. The staff Calendar tab reads actual Google events
for a bounded week through an admin-only API; credentials must have calendar
read permission as well as existing booking permissions.

Gemini search now caps each read timeout at 15 seconds and opens a short cooldown
after provider failures. If Gemini cannot rank authorized candidates, the app
shows source matches with no model relevance score and no generated answer.
Access/approval checks and the existing calibrated Cohere threshold remain in
force. This improves outage behavior; it does not restore an external project's
quota or guarantee Gemini availability. Query/source text and provider response
bodies are never included in the safe error diagnostics.
The managed-service entry point also initializes console logging even when it
supplies an existing store. This makes INFO-level `rerank.gemini.failed` events
with safe status/reason fields visible in service logs and the operator log view.

Render reference: https://render.com/docs/blueprint-spec#referencing-service-properties
