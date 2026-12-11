# GSME Muse setup and release verification guide (updated for 0.23.3)

This is the operator sequence for running the 0.23.3 code locally and preparing the existing hosted application for company use. Follow it in order: services and secrets first, then identity and documents, then schedules and meetings, then acceptance tests. The `check` branch is for review; the current Render Blueprints still select `dev`, so pushing `check` alone does **not** deploy this release.

## 1. Choose the deployment path and protect existing data

Use `render.yaml` for the existing `gsme-muse` web service plus hourly schedule collector. Use `render.admin.yaml` only if you want the separate admin site against that existing core. Do not apply `render.separated.yaml` to the current service: it creates a new public gateway, private core and collector, and needs a coordinated migration of PostgreSQL, Qdrant and source artifacts. See [the separated-deployment guide](DEPLOY_SEPARATED.md) before choosing that replacement.

Before changing the existing hosted service, record its service URL, tenant, PostgreSQL database, Qdrant cluster/collection, disk mount, active Blueprint, admin URL and current document counts. Back up PostgreSQL and the artifact disk; retain either a Qdrant snapshot or a tested approved-vector rebuild procedure. A file, its review/version row and its vector point must remain consistent. Do not delete Docker volumes or `data/` as repository cleanup. Set a retention and restore owner, and perform a restoration exercise before a company launch.

Rotate any Cohere/Gemini keys, database password and operator token previously pasted into chat. Store replacements only in a local `.env` or server secret settings, never in Git, a document, a browser field or a screenshot. Approval flags mean the organization authorizes sending accepted content to that provider; they are not technical substitutes for permission.

## 2. Run locally on Windows

1. Open PowerShell in the repository. Install Python 3.11+ and Docker Desktop with Linux containers. Create a fresh **isolated** virtual environment if the current one fails `pip check`; do not reuse one with `include-system-site-packages = true` for release validation.
2. Install the project and start its local services:

   ```powershell
   cd "D:\Desktop\GSME\RAG CODE"
   py -3 -m venv .venv-release
   .\.venv-release\Scripts\python.exe -m pip install -e ".[storage,hosted,test]"
   .\.venv-release\Scripts\python.exe -m pip check
   docker compose -f compose.local.yaml up -d
   docker compose -f compose.local.yaml ps
   ```

3. If `.env` does not exist, copy `.env.example` once. If it exists, **edit it in place**; copying again would overwrite private settings. Use one assignment per key. Set `GSME_POSTGRES_PASSWORD` to the password used by Compose and set the matching URL-encoded password in `GSME_DATABASE_URL`. The local Qdrant URL is `http://127.0.0.1:6333`; leave `GSME_QDRANT_API_KEY` empty for the local Compose instance. Keep `GSME_DATA_DIR=./data`, `GSME_HOSTED_ORIGIN=http://127.0.0.1:8020` and one stable `GSME_HOSTED_TENANT`.
4. Set a new random `GSME_REVIEW_AUTH_TOKEN` and `GSME_AUTHORIZED_REVIEWERS` for local review. Add `COHERE_API_KEY` only if approved. Set `GSME_EXTERNAL_CONTENT_APPROVED=yes` for external embeddings, `GSME_RERANK_CONTENT_APPROVED=yes` for reranking, and `GSME_ANSWER_CONTENT_APPROVED=yes` for generation **only when each corresponding company-content transfer is authorized**. The three permissions are separate.
5. In separate terminals start the chatbot and local operator console:

   ```powershell
   .\.venv-release\Scripts\python.exe -m gsme_rag.hosted.app
   .\.venv-release\Scripts\python.exe -m gsme_rag.storage.admin
   ```

   Open `http://127.0.0.1:8020` for chat and `http://127.0.0.1:8010/admin` for the operator. The admin API reference is `http://127.0.0.1:8010/docs`; it is not the chatbot. Restart both processes after `.env` edits. Do not launch a second process on an occupied port.

6. For local PDF comparison, verify Tesseract and English data. Optional Docling is installed with `pip install -e ".[pdf]"`; the standard hosted Dockerfile does **not** include it. For local website sync install `.[websync]` and `python -m playwright install chromium`, or use the configured installed Edge channel. These extras are not required for ordinary text FAQ chat.

## 3. Populate and update the shared document library

The hosted browser **+** creates an owner-only upload; it is not the shared-library publishing tool. To publish FAQs and technical documents for everyone, use the operator console's Documents workflow. Select the correct tenant and a real embedding provider; add the original file, inspect its source preview, normalized Markdown, warning and accepted/held counts, and let clean passages index. Publish that exact version as shared only after the document-level confirmation. Held OCR, formulas, charts, inferred tables and missing-link answers require source review; do not bulk-approve them merely to clear a count.

For an updated FAQ or manual, select the existing logical document and choose **Update selected document**. This creates a new version; uploading the same filename through the chatbot does not replace it. Check changed and removed content against the original, index the newly accepted passages, then publish the new current version. Prior versions remain for provenance. There is no automatic folder watcher or zero-gap publication promise. Recheck citations and source opening after the switch.

Use one tenant consistently. A new Render database/disk/Qdrant cluster starts with an empty library; deployment does not upload the files from your Windows computer. Either migrate all three stores consistently or ingest/review/index the approved originals in the new environment. Confirm the chatbot sidebar shows the intended shared files and that their original documents open.

## 4. Enable and verify Full and Shared website schedules

The public sources are [Full Block](https://www.musesemi.com/full-block-tapeout-schedule) and [Shared Block](https://www.musesemi.com/shared-block-tapeout-schedule). The importer uses Playwright to read the dynamic widget payload **and** its rendered cells, then validates and versions both tables. It does not OCR screenshots. Keep unverified source dates quarantined; the two 22nm `03/17/0206` ship cells must not be changed to a guessed year in trusted search.

For local inline mode, set `GSME_MUSE_SYNC_ENABLED=yes` and `GSME_MUSE_SYNC_MODE=inline`, then run one check:

```powershell
.\.venv-release\Scripts\python.exe -m gsme_rag.schedules.sync
```

Compare returned Full/Shared row counts, quarantined count, source URLs and checked time with the rendered website. `changed:false` means the trusted rows are unchanged; it does not mean the fetch was skipped. Try simple, filtered, typo, ambiguous and negative schedule questions. A typed date answer must carry the source check time. In inline mode the app also checks stale sources on demand; running the CLI is useful for an immediate operator check, not required for every question.

On Render, the `render.yaml` collector runs hourly in a separate Chromium image. Set `GSME_MUSE_SYNC_ENABLED=yes`, `GSME_MUSE_SYNC_MODE=external`, the shared generated transfer secret, the collector's private app hostport, and a freshness limit appropriate to the schedule (`render.yaml` uses 7200 seconds). Trigger one collector run and inspect its **run logs**, not only build logs. A successful pair must appear under Admin > website/schedule source status. If the collector has not published a fresh pair, schedule answers must refuse stale dates. The website can still change between successful hourly checks.

## 5. Configure open email sign-up and administrator roles

The existing application can use Render PostgreSQL for application data while Supabase handles Auth. Moving the application database to Supabase PostgreSQL is optional and is **not** an automatic data migration. Do not maintain two writable copies of application tables. Keep the browser away from either database's direct credentials.

1. In Supabase create the intended Auth project. Set `GSME_SUPABASE_URL` and its **publishable** key on the app core, not an Auth secret in the browser. Enable public email sign-up and email confirmation. Configure the hosted Site URL and `<hosted origin>/api/auth/callback` Redirect URL; preserve any local callback. [Supabase's redirect guide](https://supabase.com/docs/guides/auth/redirect-urls) explains the allowlist.
   In **Authentication → Email Templates**, inspect **Confirm sign up**. Its button must use `href="{{ .RedirectTo }}?token_hash={{ .TokenHash }}&type=email"` for this server callback. The default `{{ .ConfirmationURL }}` can verify the user at Supabase and return an implicit session fragment that this server cannot exchange. Change **Magic link** to the same `type=email` callback for existing passwordless accounts. Set **Reset password** to `href="{{ .RedirectTo }}?token_hash={{ .TokenHash }}&type=recovery"`. Keep these templates separate and test each with one isolated account; do not place access tokens or passwords in the template. The application never reads or changes templates through the API. If `{{ .RedirectTo }}` is empty, confirm the exact callback URL is allowlisted and the app's `GSME_HOSTED_ORIGIN` is correct. [Supabase email templates](https://supabase.com/docs/guides/auth/auth-email-templates) describe `TokenHash` and server-side verification.
2. Configure custom SMTP and test delivery to a personal Gmail address and a company address. Supabase's built-in sender limits delivery; [Supabase's SMTP guide](https://supabase.com/docs/guides/auth/auth-smtp) is the setup reference.
3. Create the designated first administrator in Supabase Auth, copy their **Auth User UID**, and set `GSME_COMPANY_ADMIN_SUBJECTS=supabase:<UUID>` privately on the core. Anyone else can register and, after email verification, receives ordinary `member` access. Email domain never grants admin. Only this designated owner can grant `admin`; other admins can assign `viewer`, `member` or `disabled` in Team access.
4. Test password signup, email confirmation, password sign-in, resend confirmation, recovery and password reset, refresh, sign-out, role assignment, disabled-user denial, and private-document ownership from a second account. Confirmation with `token_hash` can be opened in a different browser; older PKCE `code` links require the browser that started sign-in. Add `GSME_SUPABASE_SERVICE_ROLE_KEY` **only on the core** if you choose periodic Auth-side user rechecks; it is privileged and not required for initial sign-in.

## 6. Connect a dedicated Google Calendar and test bookings

1. Choose one authentication mode for the dedicated booking calendar. The existing OAuth refresh-token flow remains supported. Alternatively, for a server-to-server deployment, enable the Calendar API in Google Cloud and create a service account. This code requests `https://www.googleapis.com/auth/calendar.events` for reading/creating/updating/deleting events and `https://www.googleapis.com/auth/calendar.freebusy` for availability. The provider refreshes credentials through `google-auth` and caches them in process until they are near expiry.
2. Use an existing user-owned dedicated calendar (for example, `GSME Bookings`) and share it with the service account's `client_email` as **Make changes to events**. The app does not create calendars. Direct sharing is for this one calendar; it does not need domain-wide delegation. If Workspace policy blocks sharing to the service-account identity, keep using OAuth. Domain-wide delegation/impersonation is not implemented. Google cautions against creating a calendar as the service-account owner because ownership can cause unexpected behavior: [calendar ownership guidance](https://developers.google.com/workspace/calendar/api/concepts/events-calendars). The required permission level is described in [Calendar sharing](https://developers.google.com/workspace/calendar/api/concepts/sharing).
3. For local service-account testing, store the downloaded JSON key outside source control, set `GSME_CALENDAR_SERVICE_ACCOUNT_FILE` in `.env` to its local path, and leave it unset/empty to use OAuth instead. If that path is configured, it takes precedence; a missing, malformed or unauthorized key fails safely and will **not** fall back to OAuth. Never paste the JSON into chat, a log, an environment-variable value, or a committed file. `.gitignore` and `.dockerignore` exclude common service-account JSON filenames.
4. On Render, add the service-account JSON under the core service's **Environment → Secret Files** (for example, filename `google-calendar-service-account.json`) and set `GSME_CALENDAR_SERVICE_ACCOUNT_FILE=/etc/secrets/google-calendar-service-account.json`. Do not place the JSON contents in `render.yaml` or a normal environment variable. Render documents runtime secret files at [Environment Variables and Secrets](https://render.com/docs/configure-environment-variables). Alternatively, leave the service-account path empty and continue configuring the existing `GSME_CALENDAR_CLIENT_ID`, `GSME_CALENDAR_CLIENT_SECRET`, and `GSME_CALENDAR_REFRESH_TOKEN` OAuth values. Do not set Render's OAuth refresh-token file variable to a Windows path.
5. Run `python tools/check_company_integrations.py --calendar-id "YOUR_TEST_CALENDAR_ID"`. It reports which auth mode is selected and performs only a read-only free/busy request; it does not create, edit, or cancel events. Then sign in as a company admin and register the exact existing calendar ID, name and timezone in Admin > Calendar setup. The integration check verifies access but does not prove that event creation/cancellation works; do not test writes against a production calendar without an explicitly approved test procedure.

## 7. Deploy the existing Render stack and optional admin site

1. Review and merge the tested `check` branch into `dev` when ready; all three current Render Blueprints have `branch: dev`. Pushing `check` alone does not redeploy them. In Render inspect the service's Runtime: use Docker, repository root as build context and the repository Dockerfile. Leave Docker Command empty so the image starts `python -m gsme_rag.hosted.deploy`.
2. Use a managed PostgreSQL database in the same region and set `GSME_DATABASE_URL` to its **internal** connection URL on the app service. A laptop's `127.0.0.1` URL points at the container itself and will not reach your Windows Docker database. An external PostgreSQL URL is for a local SQL client; keep it secret. [Render's PostgreSQL connection guide](https://render.com/docs/postgresql-creating-connecting) distinguishes the two.
3. Create or use a Qdrant Cloud cluster. Copy its HTTPS cluster URL into `GSME_QDRANT_URL` and its **Database API key** into `GSME_QDRANT_API_KEY` on the core. This is not a Qdrant Cloud management key. See [Qdrant's cluster setup](https://qdrant.tech/documentation/cloud/getting-started/). Keep the artifact disk mounted at `/var/data` and `GSME_DATA_DIR=/var/data/gsme`.
4. Set the exact HTTPS `GSME_HOSTED_ORIGIN`, stable tenant, provider keys and authorized content flags on the core. Keep `GSME_LOCAL_OUTAGE_FALLBACK=no` on Render unless an Ollama service is **actually reachable from Render**. Optional Gemini recovery also needs a model, key, content approval and `GSME_ANSWER_FALLBACK_PROVIDER=gemini`.
5. Configure Supabase and Calendar as above. On an existing Blueprint, new `sync:false` settings must be added manually to the Render service Environment page; they are only prompted during initial Blueprint creation. [Render's Blueprint reference](https://render.com/docs/blueprint-spec) describes this behavior.
6. Deploy the app and collector. Check `/health/live` and `/health/ready`, then open a published FAQ, ask a cited positive and a negative question, test source links, upload/index one permitted test file, and run a schedule lookup after a successful collector run. Readiness verifies dependencies/schema/artifact writes, not model quality or library completeness.
7. If a separate admin URL is needed, set a new 32+ character `GSME_ADMIN_GATEWAY_SECRET` on the existing core; keep hosted admin enabled only with a strong `GSME_REVIEW_AUTH_TOKEN` and an authorized reviewer list. Deploy `render.admin.yaml` as an **additive** service, then set the resulting HTTPS `GSME_ADMIN_ORIGIN` on the core and add the admin callback to Supabase's Redirect URLs. Sign in as a company admin and test both the company operations and advanced document review. Do not expose the local port-8010 console directly to the internet.

## 8. Run acceptance checks and record what is still open

Use a separate database named `gsme_rag_test...` and loopback Qdrant for integration tests. Never point destructive fixtures at the production database or set a misleading test URL. Run:

```powershell
.\.venv-release\Scripts\python.exe -m pip check
.\.venv-release\Scripts\python.exe -B -m pytest -q
.\.venv-release\Scripts\python.exe -B tools/verify_hosted_ui.py --guest
.\.venv-release\Scripts\python.exe -B tools/verify_console_ui.py
```

The 8 December 2026 local run produced 474 passed and 68 skipped under pytest; the optional synthetic Edge browser flow passed 2 tests. These results predate the 0.23.3 self-sign-up changes and must be rerun before release. They do not include a real database/vector integration run on this machine because PostgreSQL, Qdrant and Docker were unavailable. Record the skipped reasons and rerun with isolated services and source fixtures. Then make a source-checked evaluation set across FAQs, long manuals and schedules: positive, near-topic negative, typo, ambiguous, follow-up, private-access and stale-date cases. For each case save the expected source and result, whether it reached top 1/top K, reranker order, citation accuracy, refusal quality, latency and provider errors. Do not report 100% accuracy from unreviewed or skipped cases.

For an actual company release also verify: key rotation, HTTPS and cookie behavior, self-signup email delivery, role changes, private cross-user isolation, one real calendar event and cancellation, fresh website imports, document updates, alerting, provider quota, backup/restore, and a tested rollback to the previous version. If any gate fails, keep the previous deployment and use request IDs plus service logs to diagnose it.
