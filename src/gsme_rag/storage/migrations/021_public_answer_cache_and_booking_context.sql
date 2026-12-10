-- Only source-checked public FAQ answers may be shared across app processes.
CREATE TABLE hosted_public_answer_cache (
    tenant_id text NOT NULL,
    cache_key text NOT NULL,
    response jsonb NOT NULL,
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, cache_key)
);
CREATE INDEX hosted_public_answer_cache_expires_idx ON hosted_public_answer_cache (expires_at);
ALTER TABLE hosted_public_answer_cache ENABLE ROW LEVEL SECURITY;

-- A requester explicitly opts in before a bounded context snapshot is shown to staff.
ALTER TABLE calendar_bookings ADD COLUMN shared_context text;
