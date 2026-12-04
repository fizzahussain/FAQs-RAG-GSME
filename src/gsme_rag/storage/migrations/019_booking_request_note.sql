ALTER TABLE calendar_bookings ADD COLUMN request_note text
    CHECK(request_note IS NULL OR length(request_note) <= 1200);
