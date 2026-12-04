-- Contact details are user-supplied, not proof of identity or company membership.
ALTER TABLE calendar_bookings ADD COLUMN requester_name text;
ALTER TABLE calendar_bookings ADD COLUMN requester_email text;
