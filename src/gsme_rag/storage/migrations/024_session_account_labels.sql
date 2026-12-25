-- Provider-verified account labels travel with the opaque application session.
-- They are display-only. Roles and document ownership still use subject UUIDs.
ALTER TABLE hosted_company_sessions ADD COLUMN email text;
ALTER TABLE hosted_company_sessions ADD COLUMN display_name text;
