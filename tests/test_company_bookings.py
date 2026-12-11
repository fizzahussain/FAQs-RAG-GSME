"""Booking lifecycle and security without Google writes or company content."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
from threading import RLock
from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase, skipUnless
from unittest.mock import Mock, MagicMock, patch, call
from uuid import uuid4

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from gsme_rag.hosted.access import Principal
from gsme_rag.hosted.app import create_hosted_app
from gsme_rag.hosted.bookings import BookingService, BookingProposal, BookingReschedule, TimeWindow, ResourceInput
from gsme_rag.hosted.calendar_provider import GoogleCalendar, CalendarUnavailable
from gsme_rag.hosted.identity import InvalidIdentity
from gsme_rag.hosted.roles import CompanyRoles
from gsme_rag.hosted.supabase import SupabaseAuth
from gsme_rag.storage.config import Settings
from tests.integration_env import isolated_postgres


class CalendarFixture:
    enabled = True

    def __init__(self):
        self.events = {}
        self.writes = 0
        self.fail_after_write = False
        self.external_busy = False
        self.fail_after_reschedule = False

    def busy(self, calendar, start, end):
        return [(start, end)] if self.external_busy else []

    def get(self, calendar, event_id):
        return self.events.get(event_id)

    def create(self, resource, row):
        self.writes += 1
        event = {"id": row["event_id"], "status": "confirmed",
            "start": {"dateTime": row["starts_at"].isoformat()},
            "end": {"dateTime": row["ends_at"].isoformat()},
            "extendedProperties": {"private": {"gsme_booking_id": str(row["id"])}}}
        self.events[row["event_id"]] = event
        if self.fail_after_write:
            raise CalendarUnavailable("Synthetic lost response")
        return event

    def cancel(self, calendar, event_id):
        self.events.pop(event_id, None)

    def busy_except(self, calendar, start, end, event_id, timezone_name="UTC"):
        return self.external_busy or any(e["id"] != event_id and
            datetime.fromisoformat(e["start"]["dateTime"]) < end and
            datetime.fromisoformat(e["end"]["dateTime"]) > start for e in self.events.values())

    def reschedule(self, resource, row, start, end):
        event = self.events[row["event_id"]]
        event["start"]["dateTime"] = start.isoformat()
        event["end"]["dateTime"] = end.isoformat()
        if self.fail_after_reschedule:
            raise CalendarUnavailable("Synthetic lost response")
        return deepcopy(event)


class MemoryBookingStore:
    """Transaction fixture only; real SQL/concurrency tests use PostgreSQL below."""
    def __init__(self, tenant, resource):
        self.tenant, self.resource, self.rows, self.lock = tenant, resource, {}, RLock()
        self.roles = {}

    @contextmanager
    def connect(self):
        with self.lock:
            previous = deepcopy(self.rows)
            try:
                yield self
            except BaseException:
                self.rows = previous
                raise

    def execute(self, sql, values=()):
        sql = " ".join(sql.split())
        result = None
        if sql.startswith("SELECT role FROM company_members"):
            role = self.roles.get(values[1])
            result = {"role": role} if role else None
        elif sql.startswith("SELECT * FROM booking_resources"):
            result = self.resource if values[0] == self.tenant and values[1] == self.resource["id"] else None
        elif sql.startswith("SELECT * FROM calendar_bookings"):
            if "idempotency_key=%s" in sql:
                result = next((r for r in self.rows.values() if (r["tenant_id"], r["owner_subject"], r["idempotency_key"]) == values), None)
            else:
                tenant, key = values[:2]
                row = self.rows.get(key)
                result = row if row and row["tenant_id"] == tenant and (len(values) == 2 or row["owner_subject"] == values[2]) else None
        elif sql.startswith("SELECT 1 FROM calendar_bookings"):
            tenant, resource, end, start, _, _, exclude, _ = values
            result = next((r for r in self.rows.values() if r["tenant_id"] == tenant
                and r["resource_id"] == resource and r["id"] != exclude and
                ((r["state"] in {"creating", "confirmed", "cancelling", "rescheduling"}
                  and r["starts_at"] < end and r["ends_at"] > start) or
                 (r["state"] == "rescheduling" and r.get("reschedule_starts_at") < end
                  and r.get("reschedule_ends_at") > start))), None)
        elif sql.startswith("INSERT INTO calendar_bookings"):
            keys = ("id", "tenant_id", "owner_subject", "resource_id", "title", "starts_at", "ends_at",
                    "expires_at", "idempotency_key", "request_sha256", "event_id", "requester_name", "requester_email")
            result = dict(zip(keys, values), state="proposed")
            self.rows[result["id"]] = result
        elif sql.startswith("UPDATE calendar_bookings"):
            state = sql.split("state='")[1].split("'")[0]
            result = self.rows[values[-1]]
            result["state"] = state
            if state == "rescheduling":
                result["reschedule_starts_at"], result["reschedule_ends_at"] = values[:2]
            elif "SET starts_at=%s" in sql:
                result["starts_at"], result["ends_at"] = values[:2]
                result["reschedule_starts_at"] = result["reschedule_ends_at"] = None
            if "reviewed_by=%s" in sql:
                result["reviewed_by"] = values[0]
        elif sql.startswith("INSERT INTO company_action_audit"):
            pass
        elif sql.startswith("INSERT INTO booking_email_outbox"):
            pass
        else:
            raise AssertionError("Unsupported test SQL: " + sql)
        return Mock(fetchone=lambda: deepcopy(result))


class LifecycleCases:
    def approved(self, owner, booking_id):
        self.service.confirm(owner, booking_id)
        return self.service.approve(self.reviewer, booking_id)

    def proposal(self, **changes):
        body = dict(resource_id=self.resource["id"], title="Synthetic meeting",
                    starts_at=self.now+timedelta(days=1), ends_at=self.now+timedelta(days=1, hours=1),
                    idempotency_key=uuid4())
        body.update(changes)
        return BookingProposal(**body)

    def test_confirmation_is_required_and_idempotent(self):
        body = self.proposal()
        result = self.service.propose(self.owner, body)
        self.assertEqual(result["state"], "proposed")
        self.assertEqual(self.provider.writes, 0)
        again = self.service.propose(self.owner, body)
        self.assertEqual(result["id"], again["id"])
        confirmed = self.approved(self.owner, result["id"])
        self.assertEqual(confirmed["state"], "confirmed")
        self.approved(self.owner, result["id"])
        self.assertEqual(self.provider.writes, 1)

    def test_submission_requires_staff_approval_and_pending_can_be_cancelled(self):
        result = self.service.propose(self.owner, self.proposal())
        for _ in range(2):
            submitted = self.service.confirm(self.owner, result["id"])
            self.assertEqual(submitted["state"], "pending_approval")
        self.assertEqual(self.provider.writes, 0)
        self.assertEqual(self.service.cancel(self.owner, result["id"])["state"], "cancelled")
        with self.assertRaises(HTTPException):
            self.service.approve(self.reviewer, result["id"])
        self.assertEqual(self.provider.writes, 0)

    def test_deny_is_repeatable_and_cannot_be_overridden_by_requester(self):
        result = self.service.propose(self.owner, self.proposal())
        self.service.confirm(self.owner, result["id"])
        for _ in range(2):
            self.assertEqual(self.service.deny(self.reviewer, result["id"])["state"], "denied")
        for action, actor in ((self.service.confirm, self.owner), (self.service.approve, self.reviewer)):
            with self.assertRaises(HTTPException):
                action(actor, result["id"])
        self.assertEqual(self.provider.writes, 0)

    def test_drafts_cannot_be_approved_before_owner_submits(self):
        result = self.service.propose(self.owner, self.proposal())
        for action in (self.service.approve, self.service.deny):
            with self.assertRaises(HTTPException) as error:
                action(self.reviewer, result["id"])
            self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.provider.writes, 0)

    def test_lost_provider_response_recovers_same_event(self):
        result = self.service.propose(self.owner, self.proposal())
        self.provider.fail_after_write = True
        with self.assertRaises(CalendarUnavailable):
            self.approved(self.owner, result["id"])
        self.provider.fail_after_write = False
        self.assertEqual(self.approved(self.owner, result["id"])["state"], "confirmed")
        self.assertEqual(self.provider.writes, 1)

    def test_owner_and_tenant_boundaries(self):
        result = self.service.propose(self.owner, self.proposal())
        for operation in (self.service.confirm, self.service.cancel):
            with self.assertRaises(HTTPException) as error:
                operation(Principal("supabase:"+str(uuid4())), result["id"])
            self.assertEqual(error.exception.status_code, 404)
        another = BookingService(self.store, "another-tenant", self.provider, clock=lambda: self.now)
        with self.assertRaises(HTTPException):
            another.confirm(self.owner, result["id"])
        self.assertEqual(self.provider.writes, 0)

    def test_overlap_blocked_and_adjacent_booking_allowed(self):
        first = self.service.propose(self.owner, self.proposal())
        self.approved(self.owner, first["id"])
        second = self.service.propose(self.owner, self.proposal())
        with self.assertRaises(HTTPException) as error:
            self.approved(self.owner, second["id"])
        self.assertEqual(error.exception.status_code, 409)
        third = self.service.propose(self.owner, self.proposal(starts_at=self.now+timedelta(days=1,hours=1),
                                    ends_at=self.now+timedelta(days=1,hours=2)))
        self.assertEqual(self.approved(self.owner, third["id"])["state"], "confirmed")

    def test_live_busy_expiry_and_changed_idempotency_key(self):
        body = self.proposal()
        result = self.service.propose(self.owner, body)
        with self.assertRaises(HTTPException):
            self.service.propose(self.owner, body.model_copy(update={"title": "Different request"}))
        self.provider.external_busy = True
        with self.assertRaises(HTTPException) as error:
            self.approved(self.owner, result["id"])
        self.assertEqual(error.exception.status_code, 409)
        self.provider.external_busy = False
        self.service.clock = lambda: self.now + timedelta(minutes=11)
        # Submitted requests remain reviewable after the ten-minute draft expiry.
        self.assertEqual(self.service.approve(self.reviewer, result["id"])["state"], "confirmed")
        expired = self.service.propose(self.owner, self.proposal())
        self.service.clock = lambda: self.now + timedelta(minutes=22)
        with self.assertRaises(HTTPException):
            self.service.confirm(self.owner, expired["id"])
        self.assertEqual(self.provider.writes, 1)

    def test_cancel_is_owner_only_repeatable_and_releases_slot(self):
        result = self.service.propose(self.owner, self.proposal())
        self.approved(self.owner, result["id"])
        self.assertEqual(self.service.cancel(self.owner, result["id"])["state"], "cancelled")
        self.assertEqual(self.service.cancel(self.owner, result["id"])["state"], "cancelled")
        self.assertFalse(self.provider.events)
        replacement = self.service.propose(self.owner, self.proposal())
        self.assertEqual(self.approved(self.owner, replacement["id"])["state"], "confirmed")

    def test_parallel_confirmations_create_only_one_event(self):
        first = self.service.propose(self.owner, self.proposal())
        second = self.service.propose(self.owner, self.proposal())
        def confirm(booking):
            try:
                return self.approved(self.owner, booking["id"])["state"]
            except HTTPException as error:
                return error.status_code
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(confirm, [first, second]))
        self.assertCountEqual(results, ["confirmed", 409])
        self.assertEqual(self.provider.writes, 1)


class BookingUnitTests(LifecycleCases, TestCase):
    def setUp(self):
        self.now = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.resource = dict(id=uuid4(), calendar_id="synthetic@example.test", timezone="Asia/Karachi")
        self.store = MemoryBookingStore("tenant", self.resource)
        self.provider, self.owner = CalendarFixture(), Principal("supabase:" + str(uuid4()))
        self.service = BookingService(self.store, "tenant", self.provider, clock=lambda: self.now)
        self.reviewer = Principal("supabase:" + str(uuid4()))
        self.store.roles[self.reviewer.subject] = "admin"

    def test_member_cannot_review_and_admin_cannot_review_own_request(self):
        result = self.service.propose(self.owner, self.proposal())
        self.service.confirm(self.owner, result["id"])
        self.store.roles[self.owner.subject] = "member"
        for action in (self.service.approve, self.service.deny):
            with self.assertRaises(HTTPException) as error:
                action(self.owner, result["id"])
            self.assertEqual(error.exception.status_code, 403)
        self.assertEqual(self.provider.writes, 0)
        self.store.roles[self.owner.subject] = "admin"
        for action in (self.service.approve, self.service.deny):
            with self.assertRaises(HTTPException) as error:
                action(self.owner, result["id"])
            self.assertEqual(error.exception.status_code, 403)

    def test_admin_reschedule_and_cancel_keep_owner_boundary(self):
        booked = self.service.propose(self.owner, self.proposal())
        self.approved(self.owner, booked["id"])
        new_window = BookingReschedule(starts_at=self.now+timedelta(days=2),
                                       ends_at=self.now+timedelta(days=2,hours=1),confirmed=True)
        with self.assertRaises(HTTPException) as denied:
            self.service.reschedule(self.owner, booked["id"], new_window)
        self.assertEqual(denied.exception.status_code, 403)
        changed = self.service.reschedule(self.reviewer, booked["id"], new_window)
        self.assertEqual(changed["starts_at"], new_window.starts_at)
        self.assertEqual(changed["state"], "confirmed")
        self.assertEqual(self.service.cancel(self.reviewer, booked["id"], as_admin=True)["state"], "cancelled")
        self.assertEqual(self.service.cancel(self.reviewer, booked["id"], as_admin=True)["state"], "cancelled")
        self.assertFalse(self.provider.events)

    def test_admin_reschedule_busy_and_lost_response_are_safe(self):
        booked = self.service.propose(self.owner, self.proposal())
        self.approved(self.owner, booked["id"])
        window = BookingReschedule(starts_at=self.now+timedelta(days=2),
                                   ends_at=self.now+timedelta(days=2,hours=1),confirmed=True)
        self.provider.external_busy = True
        with self.assertRaises(HTTPException) as busy:
            self.service.reschedule(self.reviewer, booked["id"], window)
        self.assertEqual(busy.exception.status_code, 409)
        self.provider.external_busy = False
        self.provider.fail_after_reschedule = True
        with self.assertRaises(CalendarUnavailable):
            self.service.reschedule(self.reviewer, booked["id"], window)
        self.assertEqual(self.store.rows[booked["id"]]["state"], "rescheduling")
        with self.assertRaises(HTTPException):
            self.service.cancel(self.reviewer, booked["id"], as_admin=True)
        self.provider.fail_after_reschedule = False
        self.assertEqual(self.service.reschedule(self.reviewer, booked["id"], window)["state"], "confirmed")

    def test_admin_can_abandon_unwritten_reschedule_only(self):
        booked = self.service.propose(self.owner, self.proposal())
        self.approved(self.owner, booked["id"])
        row = self.store.rows[booked["id"]]
        row["state"] = "rescheduling"
        row["reschedule_starts_at"] = self.now + timedelta(days=2)
        row["reschedule_ends_at"] = self.now + timedelta(days=2,hours=1)
        self.assertEqual(self.service.abort_reschedule(self.reviewer, booked["id"])["state"], "confirmed")
        row["state"] = "rescheduling"
        row["reschedule_starts_at"] = self.now + timedelta(days=2)
        row["reschedule_ends_at"] = self.now + timedelta(days=2,hours=1)
        self.provider.reschedule(self.resource, row, row["reschedule_starts_at"],row["reschedule_ends_at"])
        with self.assertRaises(CalendarUnavailable):
            self.service.abort_reschedule(self.reviewer, booked["id"])


TEST_DB = os.getenv("GSME_TEST_DATABASE_URL", "")


@skipUnless(isolated_postgres(TEST_DB), "Requires an isolated gsme_rag_test PostgreSQL database")
class BookingPostgresTests(LifecycleCases, TestCase):
    def setUp(self):
        from gsme_rag.storage.postgres import EvidenceStore
        self.now = datetime.now(timezone.utc)
        self.tenant = "booking-test-" + uuid4().hex
        self.store = EvidenceStore(TEST_DB)
        self.store.migrate()
        self.resource = dict(id=uuid4(), calendar_id="synthetic@example.test", timezone="Asia/Karachi")
        with self.store.connect() as db:
            db.execute("INSERT INTO booking_resources(id,tenant_id,name,calendar_id,timezone) VALUES(%s,%s,'Synthetic',%s,%s)",
                       (self.resource["id"], self.tenant, self.resource["calendar_id"], self.resource["timezone"]))
        self.provider, self.owner = CalendarFixture(), Principal("supabase:" + str(uuid4()))
        self.service = BookingService(self.store, self.tenant, self.provider, clock=lambda: self.now)
        self.reviewer = Principal("supabase:" + str(uuid4()))
        with self.store.connect() as db:
            db.execute("INSERT INTO company_members(tenant_id,subject,role) VALUES(%s,%s,'admin')", (self.tenant,self.reviewer.subject))

    def tearDown(self):
        with self.store.connect() as db:
            for table in ("calendar_bookings", "booking_resources", "company_action_audit", "company_members"):
                db.execute(f"DELETE FROM {table} WHERE tenant_id=%s", (self.tenant,))


class CompanySecurityTests(TestCase):
    def test_timezones_durations_and_resource_ids_are_validated(self):
        for start, end in (("2030-01-01T12:00", "2030-01-01T13:00"),
                           ("2030-01-01T13:00+05:00", "2030-01-01T12:00+05:00"),
                           ("2030-01-01T12:00Z", "2030-01-02T13:00Z")):
            with self.assertRaises(ValueError):
                TimeWindow(starts_at=start, ends_at=end)
        window = TimeWindow(starts_at="2030-01-01T12:00+05:00", ends_at="2030-01-01T13:00+05:00")
        self.assertEqual(window.starts_at.hour, 7)
        with self.assertRaises(ValueError):
            BookingReschedule(starts_at="2030-01-01T12:00+05:00",ends_at="2030-01-01T13:00+05:00",confirmed=False)
        with self.assertRaises(ValueError):
            ResourceInput(name="Calendar", calendar_id="primary", timezone="Asia/Karachi")
    def test_roles_are_server_owned_and_disabled_overrides_bootstrap(self):
        store, db = Mock(), MagicMock()
        store.connect.return_value.__enter__ = Mock(return_value=db)
        store.connect.return_value.__exit__ = Mock(return_value=False)
        roles = CompanyRoles(store, "t")
        principal = Principal("supabase:" + str(uuid4()))

        db.execute.return_value.fetchone.return_value = None

        # New verified Supabase users receive Member access.
        self.assertEqual(roles.role(principal), "member")

        with patch.dict(
            os.environ,
            {"GSME_COMPANY_ADMIN_SUBJECTS": principal.subject},
        ):
            # The configured owner receives Admin access.
            self.assertEqual(roles.role(principal), "admin")
            self.assertTrue(roles.can_grant_admin(principal))

            # Explicit disabling overrides bootstrap Admin access.
            db.execute.return_value.fetchone.return_value = {
                "role": "disabled"
            }

            with self.assertRaises(HTTPException):
                roles.require(principal, "admin")

        # An ordinary administrator cannot promote another user to Admin.
        ordinary_admin = Principal("supabase:" + str(uuid4()))
        target = "supabase:" + str(uuid4())
        db.execute.return_value.fetchone.return_value = {"role": "admin"}
        with patch.dict(
            os.environ,
            {"GSME_COMPANY_ADMIN_SUBJECTS": principal.subject},
        ):
            with self.assertRaises(HTTPException):
                roles.assign(ordinary_admin, target, "admin")

        # Unverified guests cannot access Member features.
        with self.assertRaises(HTTPException):
            roles.require(Principal("guest:unverified"), "member")
    def test_supabase_uses_verified_user_not_client_role_claims(self):
        with patch.dict(os.environ, {"GSME_SUPABASE_URL": "https://example.supabase.co", "GSME_SUPABASE_PUBLISHABLE_KEY": "synthetic"}):
            auth = SupabaseAuth()
        uid = str(uuid4())
        with patch.object(auth, "_request", return_value={"id":uid, "email_confirmed_at":"now", "user_metadata":{"role":"admin"}}):
            self.assertEqual(auth.principal("token"), Principal("supabase:" + uid))
        for response in ({"id":uid}, {"id":uid,"email_confirmed_at":"now","is_anonymous":True}):
            with patch.object(auth, "_request", return_value=response):
                with self.assertRaises(InvalidIdentity):
                    auth.principal("token")
        with patch.object(auth, "_request") as request:
            auth.send_link("invited@example.test", "https://muse.example/api/auth/callback", "challenge")
            self.assertFalse(request.call_args.kwargs["body"]["create_user"])

    def test_guest_and_viewer_cannot_execute_booking_commands(self):
        store, db = Mock(), MagicMock()
        store.connect.return_value = MagicMock()
        store.connect.return_value.__enter__.return_value = db
        db.execute.return_value.fetchone.return_value = {"role":"viewer"}
        app = create_hosted_app(Settings("unused", "unused", Path("data")), store=store,
            verifier=lambda _: Principal("supabase:"+str(uuid4())), auto_worker=False,
            calendar_provider=CalendarFixture())
        body = dict(resource_id=str(uuid4()), title="Meeting", starts_at="2030-01-01T12:00Z",
                    ends_at="2030-01-01T13:00Z", idempotency_key=str(uuid4()))
        with TestClient(app, base_url="http://127.0.0.1:8020") as client:
            self.assertEqual(client.post("/api/bookings/proposals", json=body).status_code, 401)
            self.assertEqual(client.post("/api/bookings/proposals", json=body, headers={"Authorization":"Bearer verified"}).status_code, 403)
            self.assertEqual(client.put("/api/access/members", json={"subject":"google:123", "role":"admin"}, headers={"Authorization":"Bearer verified"}).status_code, 403)
            for action in ("approve", "deny"):
                path = f"/api/bookings/{uuid4()}/{action}"
                self.assertEqual(client.post(path, json={"confirmed":True}).status_code, 401)
                self.assertEqual(client.post(path, json={"confirmed":True}, headers={"Authorization":"Bearer verified"}).status_code, 403)
            self.assertEqual(client.get("/api/bookings/review").status_code, 401)
            self.assertEqual(client.get("/api/bookings/review", headers={"Authorization":"Bearer verified"}).status_code, 403)
            self.assertEqual(client.get("/api/bookings/manage").status_code, 401)
            self.assertEqual(client.get("/api/bookings/manage", headers={"Authorization":"Bearer verified"}).status_code, 403)
            for action, payload in (("admin-cancel", {"confirmed":True}),
                                    ("reschedule", {"starts_at":"2030-01-01T12:00Z",
                                                    "ends_at":"2030-01-01T13:00Z","confirmed":True}),
                                    ("reschedule/abort", {"confirmed":True})):
                path = f"/api/bookings/{uuid4()}/{action}"
                self.assertEqual(client.post(path, json=payload).status_code, 401)
                self.assertEqual(client.post(path, json=payload, headers={"Authorization":"Bearer verified"}).status_code, 403)

    def test_google_availability_errors_do_not_become_free_slots(self):
        provider = GoogleCalendar()
        with patch.object(provider, "_request", return_value={"calendars":{"cal":{"errors":[{"reason":"notFound"}]}}}):
            with self.assertRaises(CalendarUnavailable):
                provider.busy("cal", datetime.now(timezone.utc), datetime.now(timezone.utc)+timedelta(hours=1))

    def test_google_reschedule_ignores_own_event_but_blocks_other_events(self):
        provider = GoogleCalendar()
        start = datetime(2030, 1, 2, 12, tzinfo=timezone.utc)
        end = start + timedelta(hours=1)
        own = {"id":"own", "starts_at":"2030-01-02T12:00:00Z", "ends_at":"2030-01-02T13:00:00Z"}
        with patch.object(provider, "events", return_value=[own]):
            self.assertFalse(provider.busy_except("cal", start, end, "own"))
        with patch.object(provider, "events", return_value=[own, {**own, "id":"other"}]):
            self.assertTrue(provider.busy_except("cal", start, end, "own"))
        with patch.object(provider, "events", side_effect=CalendarUnavailable("unavailable")):
            with self.assertRaises(CalendarUnavailable):
                provider.busy_except("cal", start, end, "own")

    def test_google_refresh_is_cached_and_invalid_credentials_fail_closed(self):
        provider = GoogleCalendar()
        provider.client_id, provider.client_secret, provider.refresh_token = "client", "secret", "refresh"
        response = httpx.Response(200, json={"access_token":"synthetic-access", "expires_in":3600},
                                  request=httpx.Request("POST", "https://oauth2.googleapis.com/token"))
        with patch("httpx.Client") as client:
            post = client.return_value.__enter__.return_value.post
            post.return_value = response
            self.assertEqual(provider._access_token(), "synthetic-access")
            self.assertEqual(provider._access_token(), "synthetic-access")
            self.assertEqual(post.call_count, 1)
            self.assertEqual(post.call_args.kwargs["data"]["grant_type"], "refresh_token")
            provider._expiry = 0
            post.return_value = httpx.Response(400, json={"error":"invalid_grant"}, request=response.request)
            with self.assertRaises(CalendarUnavailable):
                provider._access_token()
        provider.refresh_token = ""
        with self.assertRaises(CalendarUnavailable):
            provider._access_token()

    def test_google_service_account_refresh_is_cached_with_calendar_scopes(self):
        service_file = "C:/local-secrets/google-calendar.json"

        class SyntheticCredentials:
            valid = False
            token = None

            def __init__(self):
                self.refresh_count = 0

            def refresh(self, request):
                self.refresh_count += 1
                self.token = "synthetic-service-account-token"
                self.valid = True

        credentials = SyntheticCredentials()
        environment = {
            "GSME_CALENDAR_SERVICE_ACCOUNT_FILE": service_file,
            # Service-account selection must take precedence, even if OAuth is
            # also configured, so a broken key never silently changes identity.
            "GSME_CALENDAR_CLIENT_ID": "synthetic-client",
            "GSME_CALENDAR_CLIENT_SECRET": "synthetic-secret",
            "GSME_CALENDAR_REFRESH_TOKEN": "synthetic-refresh-token",
        }
        with patch.dict(os.environ, environment):
            provider = GoogleCalendar()

        self.assertEqual(provider.auth_method, "service_account")
        self.assertTrue(provider.enabled)
        with (
            patch(
                "google.oauth2.service_account.Credentials.from_service_account_file",
                return_value=credentials,
            ) as load_credentials,
            patch("google.auth.transport.requests.Request") as request,
        ):
            self.assertEqual(
                provider._access_token(),
                "synthetic-service-account-token",
            )
            self.assertEqual(
                provider._access_token(),
                "synthetic-service-account-token",
            )

        load_credentials.assert_called_once_with(
            service_file,
            scopes=(
                "https://www.googleapis.com/auth/calendar.events",
                "https://www.googleapis.com/auth/calendar.freebusy",
            ),
        )
        self.assertEqual(credentials.refresh_count, 1)
        request.assert_called_once_with()

    def test_invalid_service_account_file_does_not_fall_back_to_oauth(self):
        with patch.dict(
            os.environ,
            {
                "GSME_CALENDAR_SERVICE_ACCOUNT_FILE": "C:/missing/key.json",
                "GSME_CALENDAR_CLIENT_ID": "synthetic-client",
                "GSME_CALENDAR_CLIENT_SECRET": "synthetic-secret",
                "GSME_CALENDAR_REFRESH_TOKEN": "synthetic-refresh-token",
            },
        ):
            provider = GoogleCalendar()

        self.assertTrue(provider.enabled)
        self.assertEqual(provider.auth_method, "service_account")
        with (
            patch(
                "google.oauth2.service_account.Credentials.from_service_account_file",
                side_effect=FileNotFoundError("synthetic private key path"),
            ) as load_credentials,
            patch("httpx.Client") as http_client,
            patch("gsme_rag.hosted.calendar_provider.emit") as emit,
        ):
            with self.assertRaises(CalendarUnavailable) as error:
                provider._access_token()

        self.assertNotIn("synthetic private key path", str(error.exception))
        load_credentials.assert_called_once()
        http_client.assert_not_called()
        emit.assert_called_once_with(
            "calendar.auth.failed",
            method="service_account",
            error_type="FileNotFoundError",
        )

    def test_service_account_401_invalidates_cached_credential_for_refresh(self):
        class SyntheticCredentials:
            def __init__(self):
                self.token = None
                self.expiry = None
                self.refresh_count = 0

            @property
            def valid(self):
                return bool(self.token)

            def refresh(self, request):
                self.refresh_count += 1
                self.token = f"synthetic-token-{self.refresh_count}"

        credentials = SyntheticCredentials()
        with patch.dict(
            os.environ,
            {
                "GSME_CALENDAR_SERVICE_ACCOUNT_FILE": "C:/local-secrets/calendar.json",
                "GSME_CALENDAR_CLIENT_ID": "",
                "GSME_CALENDAR_CLIENT_SECRET": "",
                "GSME_CALENDAR_REFRESH_TOKEN": "",
                "GSME_CALENDAR_REFRESH_TOKEN_FILE": "",
            },
        ):
            provider = GoogleCalendar()

        rejected = httpx.Response(
            401,
            request=httpx.Request(
                "GET",
                "https://www.googleapis.com/calendar/v3/calendars/test/events",
            ),
        )
        with (
            patch(
                "google.oauth2.service_account.Credentials.from_service_account_file",
                return_value=credentials,
            ),
            patch("google.auth.transport.requests.Request"),
            patch("httpx.Client") as client,
        ):
            self.assertEqual(provider._access_token(), "synthetic-token-1")
            client.return_value.__enter__.return_value.request.return_value = rejected
            with self.assertRaises(CalendarUnavailable):
                provider._request("GET", "calendars/test/events")
            self.assertIsNone(credentials.token)
            self.assertEqual(provider._access_token(), "synthetic-token-2")

        self.assertEqual(credentials.refresh_count, 2)

    def test_oauth_remains_selected_when_service_account_path_is_unset(self):
        with patch.dict(
            os.environ,
            {
                "GSME_CALENDAR_SERVICE_ACCOUNT_FILE": "",
                "GSME_CALENDAR_CLIENT_ID": "synthetic-client",
                "GSME_CALENDAR_CLIENT_SECRET": "synthetic-secret",
                "GSME_CALENDAR_REFRESH_TOKEN": "synthetic-refresh-token",
                "GSME_CALENDAR_REFRESH_TOKEN_FILE": "",
            },
        ):
            provider = GoogleCalendar()

        self.assertEqual(provider.auth_method, "oauth_refresh_token")
        self.assertTrue(provider.enabled)

    def test_integration_check_uses_selected_service_account_for_read_only_freebusy(self):
        from tools.check_company_integrations import check_calendar

        class SyntheticCredentials:
            valid = False
            token = None

            def refresh(self, request):
                self.token = "synthetic-service-account-token"
                self.valid = True

        calendar_id = "synthetic-bookings@example.test"
        response = httpx.Response(
            200,
            json={"calendars": {calendar_id: {"busy": []}}},
            request=httpx.Request(
                "POST",
                "https://www.googleapis.com/calendar/v3/freeBusy",
            ),
        )
        with patch.dict(
            os.environ,
            {
                "GSME_CALENDAR_SERVICE_ACCOUNT_FILE": "C:/local-secrets/calendar.json",
                "GSME_CALENDAR_CLIENT_ID": "",
                "GSME_CALENDAR_CLIENT_SECRET": "",
                "GSME_CALENDAR_REFRESH_TOKEN": "",
                "GSME_CALENDAR_REFRESH_TOKEN_FILE": "",
            },
        ):
            provider = GoogleCalendar()

        with (
            patch(
                "google.oauth2.service_account.Credentials.from_service_account_file",
                return_value=SyntheticCredentials(),
            ),
            patch("google.auth.transport.requests.Request"),
            patch("httpx.Client") as client,
            patch("builtins.print") as output,
        ):
            client.return_value.__enter__.return_value.request.return_value = response
            self.assertTrue(check_calendar(provider, calendar_id))

        self.assertEqual(
            client.return_value.__enter__.return_value.request.call_args.args[:2],
            (
                "POST",
                "https://www.googleapis.com/calendar/v3/freeBusy",
            ),
        )
        self.assertIn(
            call("calendar_auth_method", "service_account"),
            output.call_args_list,
        )

    def test_failed_or_mismatched_google_creation_never_confirms_booking(self):
        fixture = BookingUnitTests()
        fixture.setUp()
        result = fixture.service.propose(fixture.owner, fixture.proposal())
        with patch.object(fixture.provider, "create", return_value={"id":"wrong-event"}):
            with self.assertRaises(CalendarUnavailable):
                fixture.approved(fixture.owner, result["id"])
        self.assertEqual(fixture.store.rows[result["id"]]["state"], "creating")

    def test_google_transport_uses_stable_private_event_without_attendee_emails(self):
        provider = GoogleCalendar()
        start = datetime(2030, 1, 1, 12, tzinfo=timezone.utc)
        row = dict(id=uuid4(),event_id="b"+uuid4().hex,title="Synthetic",starts_at=start,ends_at=start+timedelta(hours=1))
        with patch.object(provider, "_request", return_value={"id":row["event_id"]}) as request:
            provider.create({"calendar_id":"test@example.test", "timezone":"Asia/Karachi"}, row)
            body = request.call_args.kwargs["body"]
            self.assertEqual(body["id"],row["event_id"])
            self.assertEqual(body["visibility"],"private")
            self.assertNotIn("attendees",body)
            self.assertNotIn("sendUpdates",request.call_args.args[1])

    def test_provider_http_failures_and_expired_identity_fail_closed(self):
        provider = GoogleCalendar()
        response = httpx.Response(503, request=httpx.Request("GET","https://www.googleapis.com/"))
        with patch.object(provider, "_access_token", return_value="synthetic"), patch("httpx.Client") as client:
            client.return_value.__enter__.return_value.request.return_value = response
            with self.assertRaises(CalendarUnavailable):
                provider.get("test@example.test", "b123")
        with patch.dict(os.environ, {"GSME_SUPABASE_URL":"https://test.supabase.co", "GSME_SUPABASE_PUBLISHABLE_KEY":"synthetic"}):
            auth = SupabaseAuth()
        response = httpx.Response(401, request=httpx.Request("GET","https://test.supabase.co/auth/v1/user"))
        with patch("httpx.Client") as client:
            client.return_value.__enter__.return_value.request.return_value = response
            with self.assertRaises(InvalidIdentity):
                auth.principal("expired")
