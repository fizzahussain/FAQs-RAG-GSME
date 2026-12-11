-- Keep the requested new slot durable while a Google Calendar update is in flight.
ALTER TABLE calendar_bookings ADD COLUMN reschedule_starts_at timestamptz;
ALTER TABLE calendar_bookings ADD COLUMN reschedule_ends_at timestamptz;
ALTER TABLE calendar_bookings DROP CONSTRAINT calendar_bookings_state_check;
ALTER TABLE calendar_bookings ADD CONSTRAINT calendar_bookings_state_check
    CHECK(state IN ('proposed','pending_approval','denied','creating','confirmed',
                    'rescheduling','cancelling','cancelled','conflict','expired'));
CREATE INDEX calendar_bookings_reschedule_slot ON calendar_bookings(resource_id,reschedule_starts_at,reschedule_ends_at)
    WHERE state='rescheduling';
