# Company accounts and data

The deployed app uses two databases for different jobs:

| System | What it stores | Where to look |
| --- | --- | --- |
| Supabase Auth | Self-registered users, confirmed email addresses, and password hashes | Supabase Dashboard → Authentication → Users |
| Render PostgreSQL | Meeting requests (`calendar_bookings`), booking calendars, company roles, documents, audit history, and hashed app sessions | Admin portal → Database records, or a PostgreSQL client |

The Supabase project's public table editor can appear empty even when Auth users exist: Auth manages its own `auth` schema. Passwords are hashed by Supabase; the app never stores an email/password table or a plaintext password. The backend sends each password sign-in to Supabase Auth and checks the returned user. The browser then receives a seven-day, HTTP-only application cookie whose hash is stored in Render PostgreSQL.

## Set up a staff account

1. In Supabase Dashboard, enable public email sign-up and email confirmation. Confirm that `GSME_SUPABASE_URL` and `GSME_SUPABASE_PUBLISHABLE_KEY` on the Render core point to this same project. Configure custom SMTP for reliable delivery to personal and company addresses.
2. Anyone can choose an email and password in the app, then confirm the email. Verified new accounts are provisioned as ordinary `member` users. A GSME email does not grant additional access. The confirmation template must link to the app callback with a token hash; see the setup guide.
3. Set the designated first administrator with `GSME_COMPANY_ADMIN_SUBJECTS=supabase:<verified-Auth-UUID>` on the core. That owner can grant Admin to other accounts. Other admins can manage users' ordinary roles, but cannot promote another admin. Email domains never grant Admin. Setting a role to `disabled` revokes app access.
4. Existing passwordless users can request a sign-in link or password recovery email, then set a password in **Account & password** within five minutes. Passwords are stored only by Supabase Auth.

For an existing app session to be rechecked against the current Supabase user record every five minutes, add `GSME_SUPABASE_SERVICE_ROLE_KEY` to the **core service's** private Render environment. Obtain it from the same Supabase project. Keep this key only on the core service; it grants broad Auth administration rights. Rechecks deny removed, unconfirmed, anonymous, or banned users. A temporary Supabase outage blocks protected requests until the check succeeds. If this key is absent, sign-ins are still verified by Supabase, but later requests use the Render session record and the company role check.

## View application records

Open the separate admin portal and choose **Database records**. Select meeting requests, calendars, team roles, or admin activity. This view accepts no SQL text and returns at most 50 recent records for your company. Only a signed-in company administrator can open it.

For full SQL access, connect a PostgreSQL client from your own computer using the **External Database URL** in the Render database's **Connect** menu. Keep that URL private. In `psql`, these read-only queries show the main tables:

In pgAdmin, register a server using the hostname, port, database name, username
and password parsed from that **external** URL. Set SSL mode to `require` when
the connection details require TLS. Do not put the whole URL in the hostname
field. Render's internal database address normally works only inside Render.
Start with read-only queries; do not run cleanup or schema changes against the
production database from pgAdmin. Supabase Auth users are not in these tables.

```sql
SELECT id, title, state, starts_at, requester_email, created_at
FROM calendar_bookings ORDER BY created_at DESC LIMIT 20;

SELECT subject, role, updated_at
FROM company_members ORDER BY updated_at DESC LIMIT 20;

SELECT name, timezone, active FROM booking_resources ORDER BY name;
```

The meeting table is `calendar_bookings`. There is no `booking_requests` table in this schema. Use a dedicated PostgreSQL account with `SELECT` privileges if several staff need direct SQL access; the Render application database URL may have broader write privileges.

## Google Calendar authentication

The booking provider supports either the existing OAuth refresh-token setup or
service-account credentials. Set `GSME_CALENDAR_SERVICE_ACCOUNT_FILE` only when
the service-account JSON is present. That setting selects service-account auth;
an unreadable/invalid key fails closed and does not fall back to OAuth. With the
path unset, the existing `GSME_CALENDAR_CLIENT_ID`, client secret and refresh
token remain the selected method. The service account requests only Calendar
event-management and free/busy scopes. Share an existing user-owned booking
calendar with its service-account email as **Make changes to events**; the app
does not create calendars or implement domain-wide delegation. On Render, put
the JSON in the core service's Secret Files and set the path to
`/etc/secrets/<filename>`. Never commit, log or paste the JSON key. See the
[deployment setup and verification guide](SETUP_AND_VERIFICATION_0.23.2.md) for
the full local/Render procedure and read-only integration check.

## Meeting context and public-answer cache

A meeting requester may explicitly share a bounded snapshot with staff: up to
five questions from their currently selected, owner-checked chat and up to three
of their earlier meeting request titles and notes. The proposal displays the
exact text before submission. AI answers and private document excerpts are not
copied. Staff see this consented snapshot, not the full chat. Without the
checkbox, no history is attached. Guests can share earlier requests from the
same booking session but cannot attach an unrelated chat.

A two-minute PostgreSQL cache shares repeated answers across app processes
**only when every retrieved passage is a currently published, approved FAQ**.
The cache key includes the question, evidence fingerprint, model and retrieval
settings. Source approval and access are checked again before reuse. Private,
mixed-source and schedule answers stay out of this shared cache. The existing
in-process owner-scoped cache still handles private repeat answers. Caching
does not replace retrieval/reranking or prove that an answer is correct.
Migration 021 creates the cache table and meeting-context column.
