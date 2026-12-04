-- Recheck active company sessions against Supabase without storing its tokens.
ALTER TABLE hosted_company_sessions
    ADD COLUMN last_auth_check_at timestamptz NOT NULL DEFAULT now();
