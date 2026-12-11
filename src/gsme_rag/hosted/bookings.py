"""Booking requests, separate staff approval, conflict checks and recovery.

No LLM writes events. Database resource locks serialize this application's
bookings. External calendar writers can still race a free/busy check.
"""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .calendar_provider import CalendarConflict, CalendarUnavailable, parse_time
from .booking_email import queue_booking_email
from .roles import CompanyRoles
from gsme_rag.observability import emit


class TimeWindow(BaseModel):
    model_config = ConfigDict(extra="forbid")
    starts_at: datetime
    ends_at: datetime

    @model_validator(mode="after")
    def valid_window(self):
        if self.starts_at.utcoffset() is None or self.ends_at.utcoffset() is None:
            raise ValueError("Include a timezone offset in start and end")
        self.starts_at = self.starts_at.astimezone(timezone.utc)
        self.ends_at = self.ends_at.astimezone(timezone.utc)
        if not timedelta(minutes=5) <= self.ends_at - self.starts_at <= timedelta(hours=8):
            raise ValueError("Choose a duration from 5 minutes to 8 hours")
        return self


class BookingProposal(TimeWindow):
    resource_id: UUID
    title: str = Field(min_length=1, max_length=160, pattern=r"\S")
    idempotency_key: UUID
    requester_name: str | None = Field(default=None, min_length=1, max_length=120, pattern=r"\S")
    requester_email: str | None = Field(default=None, min_length=3, max_length=254,
                                        pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    request_note: str | None = Field(default=None, max_length=1200)
    share_prior_context: bool = False
    context_chat_id: UUID | None = None


class ResourceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120, pattern=r"\S")
    calendar_id: str = Field(min_length=1, max_length=300, pattern=r"^[^\s/]+$")
    timezone: str = "Asia/Karachi"

    @model_validator(mode="after")
    def valid_zone(self):
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Use an IANA timezone") from None
        if self.calendar_id == "primary":
            raise ValueError("Use an explicit dedicated calendar ID")
        return self


class BookingReschedule(TimeWindow):
    confirmed: Literal[True]


def public_booking(row):
    return {k: row[k] for k in ("id", "resource_id", "title", "starts_at", "ends_at", "state", "expires_at")} | {
        "request_note": row.get("request_note"), "shared_context": row.get("shared_context")}


class BookingService:
    def __init__(self, store, tenant, provider, clock=None):
        self.store, self.tenant, self.provider = store, tenant, provider
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _resource(self, db, resource_id, lock=False, include_inactive=False):
        row = db.execute("SELECT * FROM booking_resources WHERE tenant_id=%s AND id=%s" +
                         ("" if include_inactive else " AND active") +
                         (" FOR UPDATE" if lock else ""), (self.tenant, resource_id)).fetchone()
        if not row:
            raise HTTPException(404, "Booking resource unavailable")
        return row

    def _owned(self, db, booking_id, principal, lock=False):
        row = db.execute("SELECT * FROM calendar_bookings WHERE tenant_id=%s AND id=%s AND owner_subject=%s" +
                         (" FOR UPDATE" if lock else ""), (self.tenant, booking_id, principal.subject)).fetchone()
        if not row:
            raise HTTPException(404, "Booking unavailable")
        return row

    def _audit(self, db, principal, action, booking_id):
        db.execute("INSERT INTO company_action_audit(tenant_id,actor_subject,action,target_id) VALUES(%s,%s,%s,%s)",
                   (self.tenant, principal.subject, action, str(booking_id)))
        emit("booking.action", action=action, booking_id=str(booking_id))

    def _shared_context(self, db, principal, body):
        """Capture only requester questions and their own past meeting requests.

        This is a consented snapshot for staff, not access to private documents,
        AI answers, or another person's conversation history.
        """
        if not body.share_prior_context:
            if body.context_chat_id:
                raise HTTPException(422, "Choose to share context before attaching a chat")
            return None
        lines = []
        if body.context_chat_id:
            chat = db.execute("""SELECT id FROM hosted_chats WHERE id=%s AND tenant_id=%s
                AND owner_subject=%s""", (body.context_chat_id, self.tenant, principal.subject)).fetchone()
            if not chat:
                raise HTTPException(404, "Chat not found in your workspace")
            questions = db.execute("""SELECT question FROM hosted_chat_turns WHERE chat_id=%s
                ORDER BY id DESC LIMIT 5""", (body.context_chat_id,)).fetchall()
            lines.extend("Question: " + " ".join(row["question"].split())[:180]
                         for row in reversed(questions) if row["question"].strip())
        previous = db.execute("""SELECT title,request_note,state,starts_at FROM calendar_bookings
            WHERE tenant_id=%s AND owner_subject=%s AND state<>'proposed'
            ORDER BY created_at DESC LIMIT 3""", (self.tenant, principal.subject)).fetchall()
        lines.extend("Earlier request: " + " ".join(row["title"].split())[:120] +
                     " (" + str(row["state"]) + ", " + row["starts_at"].date().isoformat() + ")" +
                     (" — " + " ".join(row["request_note"].split())[:180] if row.get("request_note") else "")
                     for row in reversed(previous))
        return "\n".join(lines)[:2000] or None

    def _reviewable(self, db, booking_id, principal):
        row = db.execute("SELECT * FROM calendar_bookings WHERE tenant_id=%s AND id=%s FOR UPDATE",
                         (self.tenant, booking_id)).fetchone()
        if not row:
            raise HTTPException(404, "Booking unavailable")
        if row["owner_subject"] == principal.subject:
            raise HTTPException(403, "Another staff member must review your booking request")
        return row

    def _managed(self, db, booking_id):
        row = db.execute("SELECT * FROM calendar_bookings WHERE tenant_id=%s AND id=%s FOR UPDATE",
                         (self.tenant, booking_id)).fetchone()
        if not row:
            raise HTTPException(404, "Booking unavailable")
        return row

    def _future(self, window):
        if window.starts_at <= self.clock() + timedelta(minutes=2):
            raise HTTPException(422, "Choose a start at least two minutes in the future")
        if window.starts_at > self.clock() + timedelta(days=366):
            raise HTTPException(422, "Choose a date within the next year")

    def _overlap(self, db, resource_id, start, end, exclude=None):
        return bool(db.execute("""SELECT 1 FROM calendar_bookings
            WHERE tenant_id=%s AND resource_id=%s
            AND ((state IN ('creating','confirmed','cancelling','rescheduling') AND starts_at<%s AND ends_at>%s)
              OR (state='rescheduling' AND reschedule_starts_at<%s AND reschedule_ends_at>%s))
            AND (%s::uuid IS NULL OR id<>%s) LIMIT 1""",
            (self.tenant, resource_id, end, start, end, start, exclude, exclude)).fetchone())

    def availability(self, resource_id, window):
        self._future(window)
        with self.store.connect() as db:
            resource = self._resource(db, resource_id)
            local_busy = self._overlap(db, resource_id, window.starts_at, window.ends_at)
        busy = self.provider.busy(resource["calendar_id"], window.starts_at, window.ends_at)
        return {"available": not local_busy and not busy, "resource_id": resource_id,
                "starts_at": window.starts_at, "ends_at": window.ends_at,
                "checked_at": self.clock(), "timezone": resource["timezone"],
                "message": "Availability is checked again when staff approve your request."}

    def propose(self, principal, body):
        if not principal.subject:
            raise HTTPException(401, "Start a booking session first")
        if not principal.company_signed_in and (not principal.subject.startswith("guest:")
                or not body.requester_name or not body.requester_email):
            raise HTTPException(422, "Guest requests require your name and contact email")
        self._future(body)
        digest = sha256(json.dumps(body.model_dump(mode="json", exclude_none=True), sort_keys=True).encode()).hexdigest()
        with self.store.connect() as db:
            self._resource(db, body.resource_id)
            row = db.execute("SELECT * FROM calendar_bookings WHERE tenant_id=%s AND owner_subject=%s AND idempotency_key=%s",
                             (self.tenant, principal.subject, body.idempotency_key)).fetchone()
            if row:
                if row["request_sha256"] != digest:
                    raise HTTPException(409, "This request key was already used for different meeting details")
                return public_booking(row)
            shared_context = self._shared_context(db, principal, body)
            booking_id = uuid4()
            row = db.execute("""INSERT INTO calendar_bookings(id,tenant_id,owner_subject,resource_id,title,starts_at,ends_at,
                state,expires_at,idempotency_key,request_sha256,event_id,requester_name,requester_email,request_note,shared_context)
                VALUES(%s,%s,%s,%s,%s,%s,%s,'proposed',%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(tenant_id,owner_subject,idempotency_key) DO NOTHING RETURNING *""",
                (booking_id, self.tenant, principal.subject, body.resource_id, body.title,
                 body.starts_at, body.ends_at, self.clock()+timedelta(minutes=10), body.idempotency_key,
                 digest, "b" + booking_id.hex, body.requester_name, body.requester_email,
                 body.request_note.strip() or None if body.request_note else None, shared_context)).fetchone()
            if not row:
                raise HTTPException(409, "Request already submitted; retry with the same request key")
            self._audit(db, principal, "booking.proposed", booking_id)
            return public_booking(row)

    def _matches_event(self, event, row, start=None, end=None):
        try:
            return (event.get("status") != "cancelled"
                and event.get("id") == row["event_id"]
                and event.get("extendedProperties", {}).get("private", {}).get("gsme_booking_id") == str(row["id"])
                and parse_time(event["start"]["dateTime"]) == (start or row["starts_at"])
                and parse_time(event["end"]["dateTime"]) == (end or row["ends_at"]))
        except (KeyError, ValueError, TypeError):
            return False

    def confirm(self, principal, booking_id):
        """The requester's confirmation submits for review; it never writes Google."""
        with self.store.connect() as db:
            row = self._owned(db, booking_id, principal, lock=True)
            if row["state"] in {"pending_approval", "creating", "confirmed"}:
                return public_booking(row)
            if row["state"] != "proposed":
                raise HTTPException(409, "This request cannot be submitted")
            if row["expires_at"] <= self.clock():
                raise HTTPException(409, "Proposal expired; choose a new time")
            self._future(TimeWindow(starts_at=row["starts_at"], ends_at=row["ends_at"]))
            row = db.execute("""UPDATE calendar_bookings SET state='pending_approval',updated_at=now()
                WHERE id=%s RETURNING *""", (booking_id,)).fetchone()
            self._audit(db, principal, "booking.submitted", booking_id)
            return public_booking(row)

    def deny(self, principal, booking_id):
        CompanyRoles(self.store, self.tenant).require(principal, "admin")
        with self.store.connect() as db:
            row = self._reviewable(db, booking_id, principal)
            if row["state"] == "denied":
                return public_booking(row)
            if row["state"] != "pending_approval":
                raise HTTPException(409, "Only pending requests can be denied; an approved booking must be cancelled")
            row = db.execute("""UPDATE calendar_bookings SET state='denied',reviewed_by=%s,
                reviewed_at=now(),updated_at=now() WHERE id=%s RETURNING *""",
                (principal.subject, booking_id)).fetchone()
            self._audit(db, principal, "booking.denied", booking_id)
            queue_booking_email(db, self.tenant, row, "denied")
            return public_booking(row)

    def approve(self, principal, booking_id):
        CompanyRoles(self.store, self.tenant).require(principal, "admin")
        # Reserve in a committed transaction before the external write. A lost
        # response leaves 'creating', so retries reconcile the same Google ID.
        with self.store.connect() as db:
            row = self._reviewable(db, booking_id, principal)
            resource = self._resource(db, row["resource_id"], lock=True)
            if row["state"] == "confirmed":
                event = self.provider.get(resource["calendar_id"], row["event_id"])
                if not event or not self._matches_event(event, row):
                    raise CalendarUnavailable("This meeting changed in Google Calendar; operator reconciliation required")
                return public_booking(row)
            if row["state"] not in {"pending_approval", "creating"}:
                raise HTTPException(409, "Only submitted requests can be approved")
            if row["state"] == "pending_approval":
                self._future(TimeWindow(starts_at=row["starts_at"], ends_at=row["ends_at"]))
                if self._overlap(db, row["resource_id"], row["starts_at"], row["ends_at"], row["id"]):
                    raise HTTPException(409, "Time overlaps another booking")
                if self.provider.busy(resource["calendar_id"], row["starts_at"], row["ends_at"]):
                    raise HTTPException(409, "Calendar is busy; choose another time")
                db.execute("""UPDATE calendar_bookings SET state='creating',reviewed_by=%s,
                    reviewed_at=now(),updated_at=now() WHERE id=%s""", (principal.subject, booking_id))
                self._audit(db, principal, "booking.approved", booking_id)
        # Serialize retries for the same resource during reconciliation too.
        with self.store.connect() as db:
            row = self._reviewable(db, booking_id, principal)
            resource = self._resource(db, row["resource_id"], lock=True)
            if row["state"] == "confirmed":
                return public_booking(row)
            if row["state"] != "creating":
                raise HTTPException(409, "Booking state changed; refresh your bookings")
            event = self.provider.get(resource["calendar_id"], row["event_id"])
            if event is None:
                if row["starts_at"] <= self.clock():
                    raise HTTPException(409, "Booking time passed; cancel this request")
                if self.provider.busy(resource["calendar_id"], row["starts_at"], row["ends_at"]):
                    # Keep the durable reservation until the user cancels or an
                    # operator reconciles; never assume a timeout means no write.
                    raise HTTPException(409, "Calendar is busy; refresh or cancel this booking")
                try:
                    event = self.provider.create(resource, row)
                except CalendarConflict:
                    event = self.provider.get(resource["calendar_id"], row["event_id"])
            if not event or not self._matches_event(event, row):
                raise CalendarUnavailable("Calendar event needs reconciliation; retry or contact the operator")
            row = db.execute("UPDATE calendar_bookings SET state='confirmed',updated_at=now() WHERE id=%s RETURNING *",
                             (booking_id,)).fetchone()
            self._audit(db, principal, "booking.confirmed", booking_id)
            queue_booking_email(db, self.tenant, row, "confirmed")
            return public_booking(row)

    def reschedule(self, principal, booking_id, window):
        """Admin-only, retryable update of the existing Google event.

        A persisted target lets a retry finish after a lost Calendar response.
        A different target is rejected until that in-flight change is resolved.
        """
        CompanyRoles(self.store, self.tenant).require(principal, "admin")
        self._future(window)
        with self.store.connect() as db:
            row = self._managed(db, booking_id)
            resource = self._resource(db, row["resource_id"], lock=True, include_inactive=True)
            if row["state"] == "confirmed" and row["starts_at"] == window.starts_at and row["ends_at"] == window.ends_at:
                event = self.provider.get(resource["calendar_id"], row["event_id"])
                if not event or not self._matches_event(event, row):
                    raise CalendarUnavailable("Calendar event changed outside Muse; operator review required")
                return public_booking(row)
            if row["state"] not in {"confirmed", "rescheduling"}:
                raise HTTPException(409, "Only confirmed meetings can be rescheduled")
            if row["state"] == "rescheduling":
                if (row["reschedule_starts_at"], row["reschedule_ends_at"]) != (window.starts_at, window.ends_at):
                    raise HTTPException(409, "Another time change is in progress; retry the original time first")
            else:
                event = self.provider.get(resource["calendar_id"], row["event_id"])
                if not event or not self._matches_event(event, row):
                    raise CalendarUnavailable("Calendar event changed outside Muse; operator review required")
                if self._overlap(db, row["resource_id"], window.starts_at, window.ends_at, row["id"]):
                    raise HTTPException(409, "That time overlaps another booking")
                if self.provider.busy_except(resource["calendar_id"], window.starts_at, window.ends_at,
                                             row["event_id"], resource["timezone"]):
                    raise HTTPException(409, "Calendar is busy; choose another time")
                db.execute("""UPDATE calendar_bookings SET state='rescheduling',reschedule_starts_at=%s,
                    reschedule_ends_at=%s,updated_at=now() WHERE id=%s""",
                    (window.starts_at, window.ends_at, booking_id))
                self._audit(db, principal, "booking.reschedule_requested", booking_id)
        with self.store.connect() as db:
            row = self._managed(db, booking_id)
            resource = self._resource(db, row["resource_id"], lock=True, include_inactive=True)
            if row["state"] == "confirmed" and (row["starts_at"], row["ends_at"]) == (window.starts_at, window.ends_at):
                return public_booking(row)
            if row["state"] != "rescheduling":
                raise HTTPException(409, "Booking changed; refresh before retrying")
            event = self.provider.get(resource["calendar_id"], row["event_id"])
            if not event:
                raise CalendarUnavailable("Calendar event missing; operator review required")
            if not self._matches_event(event, row, window.starts_at, window.ends_at):
                if not self._matches_event(event, row):
                    raise CalendarUnavailable("Calendar event changed outside Muse; operator review required")
                if self._overlap(db, row["resource_id"], window.starts_at, window.ends_at, row["id"]):
                    raise HTTPException(409, "That time overlaps another booking")
                if self.provider.busy_except(resource["calendar_id"], window.starts_at, window.ends_at,
                                             row["event_id"], resource["timezone"]):
                    raise HTTPException(409, "Calendar is busy; choose another time")
                event = self.provider.reschedule(resource, row, window.starts_at, window.ends_at)
            if not self._matches_event(event, row, window.starts_at, window.ends_at):
                raise CalendarUnavailable("Calendar update needs reconciliation; retry the same time")
            row = db.execute("""UPDATE calendar_bookings SET starts_at=%s,ends_at=%s,state='confirmed',
                reschedule_starts_at=NULL,reschedule_ends_at=NULL,updated_at=now() WHERE id=%s RETURNING *""",
                (window.starts_at, window.ends_at, booking_id)).fetchone()
            self._audit(db, principal, "booking.rescheduled", booking_id)
            queue_booking_email(db, self.tenant, row, "rescheduled")
            return public_booking(row)

    def abort_reschedule(self, principal, booking_id):
        """Release a pending target only if Google still has the original slot."""
        CompanyRoles(self.store, self.tenant).require(principal, "admin")
        with self.store.connect() as db:
            row = self._managed(db, booking_id)
            if row["state"] != "rescheduling":
                raise HTTPException(409, "No time change is in progress")
            resource = self._resource(db, row["resource_id"], lock=True, include_inactive=True)
            event = self.provider.get(resource["calendar_id"], row["event_id"])
            if not event or not self._matches_event(event, row):
                raise CalendarUnavailable("Calendar may have changed; retry the time change or contact the operator")
            row = db.execute("""UPDATE calendar_bookings SET state='confirmed',reschedule_starts_at=NULL,
                reschedule_ends_at=NULL,updated_at=now() WHERE id=%s RETURNING *""",
                (booking_id,)).fetchone()
            self._audit(db, principal, "booking.reschedule_aborted", booking_id)
            return public_booking(row)

    def cancel(self, principal, booking_id, *, as_admin=False):
        if as_admin:
            CompanyRoles(self.store, self.tenant).require(principal, "admin")
        with self.store.connect() as db:
            row = self._managed(db, booking_id) if as_admin else self._owned(db, booking_id, principal, lock=True)
            if row["state"] in {"cancelled", "denied"}:
                return public_booking(row)
            if row["state"] in {"proposed", "pending_approval"}:
                row = db.execute("UPDATE calendar_bookings SET state='cancelled',updated_at=now() WHERE id=%s RETURNING *",
                                 (booking_id,)).fetchone()
                self._audit(db, principal, "booking.cancelled", booking_id)
                queue_booking_email(db, self.tenant, row, "cancelled" if as_admin else "cancelled_by_you")
                return public_booking(row)
            if row["state"] == "rescheduling":
                raise HTTPException(409, "Finish the time change before cancelling this meeting")
            db.execute("UPDATE calendar_bookings SET state='cancelling',updated_at=now() WHERE id=%s", (booking_id,))
        with self.store.connect() as db:
            row = self._managed(db, booking_id) if as_admin else self._owned(db, booking_id, principal, lock=True)
            resource = self._resource(db, row["resource_id"], lock=True, include_inactive=True)
            if row["state"] == "cancelled":
                return public_booking(row)
            event = self.provider.get(resource["calendar_id"], row["event_id"])
            if event and event.get("status") != "cancelled":
                if not self._matches_event(event, row):
                    raise CalendarUnavailable("Event changed outside Muse; operator review required")
                self.provider.cancel(resource["calendar_id"], row["event_id"])
            row = db.execute("UPDATE calendar_bookings SET state='cancelled',updated_at=now() WHERE id=%s RETURNING *",
                             (booking_id,)).fetchone()
            self._audit(db, principal, "booking.cancelled", booking_id)
            queue_booking_email(db, self.tenant, row, "cancelled" if as_admin else "cancelled_by_you")
            return public_booking(row)
