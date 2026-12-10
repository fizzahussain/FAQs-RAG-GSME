# GSME Muse release handover through 0.23.3

This handover describes the application work after the first retrieval release, including the public schedule source, company accounts, meeting requests, deployment boundaries, and the current `check` branch. Release 0.23.3 adds public verified email sign-up and tighter administrator delegation. The 8 December test counts below were recorded before that latest sign-up change; the suite was not rerun for the 0.23.3 edits. A passing local test suite is not a claim that the hosted services, source coverage, or answer quality have been accepted in production.

## What the application does

GSME Muse has two different search paths. Document chat searches approved passages from FAQs and other uploaded documents. Tapeout schedule mode queries typed Full and Shared schedule records. The schedule path does not ask a language model to invent dates. A generated document answer must be supported by current, accessible evidence; otherwise the app reports insufficient evidence or a provider/source problem.

| Component | Current responsibility | Important boundary |
| --- | --- | --- |
| Hosted FastAPI app and browser UI | Uploads, document chat, schedule mode, history, meeting requests, company account UI | The browser does not hold database or AI provider credentials. |
| PostgreSQL | Document/version authority, review decisions, jobs, schedule rows and checks, access roles, sessions, bookings, audit records, public-answer cache | It is the source of authorization and structured schedule truth, not the vector database. |
| Qdrant | Derived vectors and text used for document candidate search | A vector hit is checked against PostgreSQL approval and access before use. |
| Artifact directory or Render disk | Original files, normalized Markdown, review manifests, raw website snapshots and logs | Database records, vectors and artifacts must be backed up or restored consistently. |
| Cohere | Document/query embeddings, normal reranking and configured Command answers | Separate content approvals and provider quota are required. |
| Gemini and local Ollama | Optional outage paths under their configured approvals and availability | Changing the answer model does not make document indexing offline. |
| Source collector | Opens the two public Muse schedule pages and sends validated evidence to the app | The hourly Render cron has no document database or vector credentials. |
| Supabase Auth | Optional public email registration and password verification | Company roles, source access and app sessions are still enforced server-side. |
| Google Calendar | Availability checks and staff-approved event writes | A schedule date is not a reservation or a meeting booking. |

The standard Render deployment remains one app service plus a separate schedule collector; a separate admin gateway can be added without moving the existing library. `render.separated.yaml` is an **opt-in replacement** with a public gateway and private core. It must not be synced over the existing service without migrating the database, Qdrant index and artifact store together. The private core still combines query serving and document work; there is no independent ingestion queue service.

## Changes since the first retrieval release

| Area | Implemented behavior | Where to inspect |
| --- | --- | --- |
| Evidence-aware document retrieval | Dense semantic search and BM25 keyword search are fused, eligible candidates are reranked, and approved passages are used to generate cited answers. Hosted chat normally considers up to 30 candidates and returns up to five results. Follow-ups carry recent user-question context, not old generated answers. | `src/gsme_rag/retrieval/`, `src/gsme_rag/generation/`, `src/gsme_rag/hosted/app.py` |
| Ingestion and review | Owner uploads advance through parsing, acceptance and indexing. Clean prose can be accepted automatically; uncertain OCR, tables, formulas, visual claims and missing source links remain held. Admin screens show source review, jobs, extraction coverage and before/after reranking. | `src/gsme_rag/parsing/`, `chunking/`, `storage/`, `storage/web/` |
| Document fidelity | PDF revisions preserve page/source locations and review gates; repeated decorative slide art is distinguished from unique figures, damaged text is held, and source-review manifests link artifacts by hash. The base hosted Docker image has Tesseract, but not optional Docling. | `src/gsme_rag/parsing/pdf.py`, `fidelity.py`, `docling_pdf.py`, `Dockerfile` |
| Authoritative schedules | Playwright reads the dynamic public Full and Shared website widgets, captures their JSON and rendered cells, validates both, and publishes a source-versioned pair. Invalid rows are quarantined; a large row-count drop needs operator inspection. Search uses typed PostgreSQL fields, exact flavors and bounded typo assumptions. | `src/gsme_rag/schedules/`, `src/gsme_rag/parsing/schedules.py` |
| Freshness and collection | In hosted external mode an hourly Render cron fetches source evidence, signs the transfer, and the app rejects old or incomplete source checks. Chat requests do not start Chromium. On the local inline mode, the app can fetch when a schedule lookup needs a refresh. | `render.yaml`, `Dockerfile.schedule`, `schedules/collector.py`, `schedules/sync.py` |
| Multi-user access | Public FAQs can be guest-readable. Any email-confirmed self-signup receives server-owned `member` access; `viewer`, `admin` and `disabled` are explicit role states. Email domains do not grant admin. Private uploads, history and bookings remain owner-scoped; administrators do not automatically see private documents. | `src/gsme_rag/hosted/access.py`, `roles.py`, `sessions.py`, `supabase.py` |
| Public verified sign-up | Release 0.23.3 lets anyone create an account with an email they can verify. Verified new accounts receive ordinary `member` access. Admin remains tied to an explicit Auth UID bootstrap or an existing administrator's assignment; email domains grant no role. | `hosted/supabase.py`, `roles.py`, `company_api.py`, sign-in UI |
| Meeting workflow | A requester checks availability and explicitly submits a request. Staff admins approve or deny; approval checks the slot again and creates or reconciles a Google event. Cancellation is a separate action. No answer text or schedule lookup books capacity. | `hosted/bookings.py`, `company_api.py`, `calendar_provider.py` |
| Deployment isolation | An optional public gateway/private core/collector Blueprint separates public-process credentials from the core. A separate admin gateway can expose the existing operator UI with company-admin sign-in while keeping its operator token server-side. | `render.separated.yaml`, `render.admin.yaml`, `hosted/gateway.py`, `admin_gateway.py` |
| Public FAQ answer cache | Release 0.23.2 adds a two-minute PostgreSQL cache only when all retrieved passages are current, approved, published public FAQ evidence. Retrieval/reranking and source checks still happen on each question. Private, mixed-source and schedule replies cannot enter this shared cache. | `hosted/public_cache.py`, `hosted/app.py`, migration 021 |
| Consented meeting context | The requester may attach up to five questions from their selected, owner-checked chat and up to three of their own prior meeting requests. The exact bounded snapshot is shown before submission; staff see that snapshot, not the full chat, AI answers or source extracts. | `hosted/bookings.py`, `company_api.py`, `hosted/web/`, migration 021 |
| Chat usability | Long answers have a clearer card layout, citations remain expandable, the active chat is easier to spot, mobile titles fit the header, and a Copy answer control appears only for answered replies. | `hosted/web/chat.js`, `chat.css` |

## How a document question is answered

1. The server resolves the browser/company identity and document scope. PostgreSQL decides which current, approved evidence points are eligible; a browser-selected filename or vector ID cannot grant access.
2. Hosted retrieval searches dense vectors and BM25 terms, fuses candidates, then uses the configured reranker. A score is a ranking signal, not a probability that an answer is true. The UI distinguishes uncited search matches from passages actually cited in an answer.
3. Generation receives bounded, source-labelled context. It returns selected source references; the application copies and validates source claims, checks current approval again, and exposes clickable citations. Unsupported or conflicting evidence can produce a refusal even when related passages were retrieved.
4. A same-chat follow-up may add recent user questions to the new search question. It does not reuse a prior answer as evidence; changing scope or source approval requires a new search.
5. Cohere quota, rate limits or connectivity can interrupt normal retrieval. The optional local recovery uses an existing lexical index and a running Ollama service. Hosted Gemini recovery is separately configured and approved. Neither fallback guarantees an answer, and neither embeds new documents when Cohere indexing is unavailable.

## How a website schedule becomes an answer

The collector uses Playwright Chromium to load the public Muse [Full](https://www.musesemi.com/full-block-tapeout-schedule) and [Shared](https://www.musesemi.com/shared-block-tapeout-schedule) pages. It reads the dynamic widget payload and the fully rendered table cells; it does not use screenshots, OCR, a vendor download key or an LLM for these rows. The app compares payload cells to the rendered rows, normalizes valid dates and columns, stores raw evidence and hashes, then atomically promotes a pair of versioned schedule documents. Unchanged data keeps its version. A failed required check, stale source or invalid matching cannot be disguised as a current answer.

Two 22nm source rows with `03/17/0206` remain quarantined. A proposed `03/17/2027` correction is not source-confirmed and has **not** been published as a trusted date. In external mode, the Blueprint's hourly collector and two-hour maximum source age mean an intrahour website edit is not immediately visible. Results show their last checked time; “live” here means freshness-checked imported evidence, not a transaction against the website on every question.

Schedule questions are parsed into typed kind, technology, flavor, milestone and date filters. Clear spelling mistakes in common schedule words can be corrected with a visible assumption. Technology numbers, flavor identifiers, dates and negations are not silently rewritten. A follow-up in the schedule tab refines the current tab's filters, then queries the latest authorized rows. Unsupported or ambiguous constraints ask for clarification.

## Identity, roles and meeting safety

Supabase Auth verifies a person's email link or password and can create accounts on self-signup. The backend issues an opaque, HttpOnly application session and stores its hash in PostgreSQL. New verified accounts receive the ordinary `member` role; admin requires the exact bootstrap Auth UID or assignment by an existing admin. Email text and domains never grant admin. Public FAQ guest access and guest meeting requests are separate from company identity. The optional Supabase service-role recheck setting can shorten the interval before an already-issued app session notices an Auth-side disablement; it must remain core-server-only.

The calendar uses an organizer's OAuth credentials and a separately registered booking resource (calendar ID, name and timezone). A meeting request is not confirmed until an administrator other than the requester approves it and Google confirms the event write. Provider-uncertain writes have a reconciliation state. An external human editing the same Google Calendar can still race an availability check, so use a dedicated calendar with limited direct writers. The new context-sharing checkbox is opt-in and does not copy private evidence into staff notes.

## Verification and current limits

| Check performed on 8 December 2026 | Result and scope |
| --- | --- |
| Full local automated suite | 474 passed, 68 skipped, 167 subtests passed. Skips are environment/fixture gated, not passes. |
| Optional real Edge browser test | 2 passed with synthetic intercepted APIs; includes sign-in, booking UI and Copy answer behavior. It does not create a real Google event. |
| Python compilation, critical Ruff rules, JavaScript syntax | Passed. |
| Local package consistency | `pip check` failed because inherited OpenTelemetry SDK 1.42.1 requires API 1.42.1 while the local API is 1.45.2. The existing `.venv` includes system site-packages and its installed project/FastAPI versions do not match `pyproject.toml`. Rebuild an isolated environment before treating local dependency results as release evidence. |
| Live PostgreSQL, Qdrant, Docker and deployed provider paths | Not verified in this check: local ports 5432/6333 and Docker daemon were unavailable. Live company sign-in, calendar event, Render backup/restore and the full company-document relevance set still need acceptance tests. |

No finite test suite can establish 100% correct retrieval for every future document and question. A company release should use a source-checked question set with answerable, ambiguous, typo, negative, stale-source and access-control cases, and record recall at K, first relevant rank, reranker movement, citation fidelity and abstention quality. Avoid lowering review gates just to increase answer rate. The companion [setup and verification guide](SETUP_AND_VERIFICATION_0.23.2.md) gives the operator steps and release gates.
