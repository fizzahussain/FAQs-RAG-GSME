-- Separate company sessions preserve all guest ownership and existing data.
-- Only hashes of opaque application credentials are retained, never OAuth tokens.
CREATE TABLE hosted_company_sessions (
    token_sha256 text PRIMARY KEY,
    tenant_id text NOT NULL,
    subject text NOT NULL CHECK (subject LIKE 'supabase:%'),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '7 days'
);
CREATE INDEX hosted_company_session_expiry_idx ON hosted_company_sessions(expires_at);
ALTER TABLE hosted_company_sessions ENABLE ROW LEVEL SECURITY;
DO $$
DECLARE browser_role text;
BEGIN
    FOREACH browser_role IN ARRAY ARRAY['anon','authenticated'] LOOP
        IF EXISTS(SELECT 1 FROM pg_roles WHERE rolname=browser_role) THEN
            EXECUTE format('REVOKE ALL ON TABLE hosted_company_sessions FROM %I', browser_role);
        END IF;
    END LOOP;
END $$;
