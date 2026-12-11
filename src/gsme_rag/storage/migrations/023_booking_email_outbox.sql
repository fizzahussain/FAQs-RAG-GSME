-- Booking emails are queued with the booking transition and retried by the app.
-- No Auth-provider credentials or email bodies are exposed through browser APIs.
CREATE TABLE booking_email_outbox (
    id uuid PRIMARY KEY,
    tenant_id text NOT NULL,
    booking_id uuid NOT NULL REFERENCES calendar_bookings(id) ON DELETE CASCADE,
    event_kind text NOT NULL CHECK(event_kind IN ('confirmed','denied','rescheduled','cancelled','cancelled_by_you')),
    recipient text NOT NULL,
    subject text NOT NULL,
    body text NOT NULL,
    attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz NOT NULL DEFAULT now(),
    locked_until timestamptz,
    delivered_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX booking_email_outbox_due ON booking_email_outbox(next_attempt_at)
    WHERE delivered_at IS NULL;
ALTER TABLE booking_email_outbox ENABLE ROW LEVEL SECURITY;
