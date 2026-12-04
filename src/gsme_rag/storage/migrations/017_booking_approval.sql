-- Preserve existing bookings; new submissions require a separate staff decision.
ALTER TABLE calendar_bookings DROP CONSTRAINT calendar_bookings_state_check;
ALTER TABLE calendar_bookings ADD CONSTRAINT calendar_bookings_state_check
    CHECK(state IN ('proposed','pending_approval','denied','creating','confirmed','cancelling','cancelled','conflict','expired'));
ALTER TABLE calendar_bookings ADD COLUMN reviewed_by text;
ALTER TABLE calendar_bookings ADD COLUMN reviewed_at timestamptz;
CREATE INDEX calendar_bookings_review_queue ON calendar_bookings(tenant_id,created_at)
    WHERE state IN ('pending_approval','creating');
