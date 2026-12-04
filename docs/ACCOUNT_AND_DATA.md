# Company accounts and data

The deployed app uses two databases for different jobs:

| System | What it stores | Where to look |
| --- | --- | --- |
| Supabase Auth | Invited users, confirmed email addresses, and password hashes | Supabase Dashboard → Authentication → Users |
| Render PostgreSQL | Meeting requests (`calendar_bookings`), booking calendars, company roles, documents, audit history, and hashed app sessions | Admin portal → Database records, or a PostgreSQL client |

The Supabase project's public table editor can appear empty even when Auth users exist: Auth manages its own `auth` schema. Passwords are hashed by Supabase; the app never stores an email/password table or a plaintext password. The backend sends each password sign-in to Supabase Auth and checks the returned user. The browser then receives a seven-day, HTTP-only application cookie whose hash is stored in Render PostgreSQL.

## Set up a staff account

1. In Supabase Dashboard, open **Authentication → Users** and invite the person's real email address. Confirm that `GSME_SUPABASE_URL` and `GSME_SUPABASE_PUBLISHABLE_KEY` on the Render core point to this same project.
2. Have the person use the link once in the same browser. In **Account & password**, set a password. They can use the prominent email/password form on later visits.
3. In the admin portal, open **Team access** and enter their Supabase User UID. Give them `member`, `viewer`, or `admin` access as appropriate. A new Auth account alone has no company access.

For an existing app session to be rechecked against the current Supabase user record every five minutes, add `GSME_SUPABASE_SERVICE_ROLE_KEY` to the **core service's** private Render environment. Obtain it from the same Supabase project. Keep this key only on the core service; it grants broad Auth administration rights. Rechecks deny removed, unconfirmed, anonymous, or banned users. A temporary Supabase outage blocks protected requests until the check succeeds. If this key is absent, sign-ins are still verified by Supabase, but later requests use the Render session record and the company role check.

## View application records

Open the separate admin portal and choose **Database records**. Select meeting requests, calendars, team roles, or admin activity. This view accepts no SQL text and returns at most 50 recent records for your company. Only a signed-in company administrator can open it.

For full SQL access, connect a PostgreSQL client from your own computer using the **External Database URL** in the Render database's **Connect** menu. Keep that URL private. In `psql`, these read-only queries show the main tables:

```sql
SELECT id, title, state, starts_at, requester_email, created_at
FROM calendar_bookings ORDER BY created_at DESC LIMIT 20;

SELECT subject, role, updated_at
FROM company_members ORDER BY updated_at DESC LIMIT 20;

SELECT name, timezone, active FROM booking_resources ORDER BY name;
```

The meeting table is `calendar_bookings`. There is no `booking_requests` table in this schema. Use a dedicated PostgreSQL account with `SELECT` privileges if several staff need direct SQL access; the Render application database URL may have broader write privileges.
