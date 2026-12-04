"""Public meeting requests use a separate, bounded browser capability."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient

from gsme_rag.hosted.access import Principal
from gsme_rag.hosted.app import HostedSettings, create_hosted_app
from gsme_rag.storage.config import Settings
from tests.test_company_bookings import CalendarFixture, MemoryBookingStore

ORIGIN = "https://muse.example.test"
HEADERS = {"Origin": ORIGIN,"X-GSME-Session":"1"}


class GuestStore(MemoryBookingStore):
    def __init__(self, tenant, resource):
        super().__init__(tenant,resource)
        self.sessions = {}
        self.limited = False

    def execute(self, sql, values=()):
        normalized = " ".join(sql.split())
        if normalized.startswith("INSERT INTO hosted_request_limits"):
            return Mock(fetchone=lambda: None if self.limited else {"requests":1})
        if normalized.startswith("DELETE FROM hosted_request_limits"):
            return Mock()
        if normalized.startswith("SELECT subject FROM hosted_guest_sessions"):
            entry = self.sessions.get(values[1])
            return Mock(fetchone=lambda: {"subject":entry[1]} if entry and entry[0] == values[0] else None)
        if normalized.startswith("INSERT INTO hosted_guest_sessions"):
            self.sessions[values[0]] = (values[1],values[2])
            return Mock()
        if normalized.startswith("SELECT id,name,timezone FROM booking_resources"):
            return Mock(fetchall=lambda: [{k:self.resource[k] for k in ("id","name","timezone")}])
        if normalized.startswith("SELECT * FROM calendar_bookings") and "ORDER BY" in normalized:
            rows = [r for r in self.rows.values() if r["tenant_id"] == values[0]]
            if "owner_subject<>" in normalized:
                rows = [r for r in rows if r["owner_subject"] != values[1] and r["state"] in {"pending_approval","creating"}]
            else:
                rows = [r for r in rows if r["owner_subject"] == values[1]]
            return Mock(fetchall=lambda: rows)
        return super().execute(sql,values)


class GuestBookingTests(TestCase):
    def setUp(self):
        resource = dict(id=uuid4(),name="GSME",calendar_id="test@example.test",timezone="Asia/Karachi")
        self.store,self.provider = GuestStore("company",resource),CalendarFixture()
        self.staff = Principal("supabase:"+str(uuid4()))
        self.store.roles[self.staff.subject] = "admin"
        self.app = create_hosted_app(Settings("unused","unused",Path("data")),
            hosted=HostedSettings(origin=ORIGIN,guest_uploads=False),store=self.store,
            verifier=lambda _:self.staff,calendar_provider=self.provider,auto_worker=False)
        self.client = TestClient(self.app,base_url=ORIGIN)
        self.other = TestClient(self.app,base_url=ORIGIN)
        self.addCleanup(self.client.close);self.addCleanup(self.other.close)
        start = datetime.now(timezone.utc)+timedelta(days=2)
        self.body = dict(resource_id=str(resource["id"]),title="Guest request",
            starts_at=start.isoformat(),ends_at=(start+timedelta(hours=1)).isoformat(),
            idempotency_key=str(uuid4()),requester_name="Visitor",requester_email="visitor@example.test")

    def test_admin_records_require_role_and_scope_queries_to_tenant(self):
        original = self.store.execute
        seen = []
        def execute(sql, values=()):
            if "FROM calendar_bookings" in sql and "ORDER BY created_at DESC LIMIT" in sql:
                seen.append((sql, values))
                return Mock(fetchall=lambda: [{"id": str(uuid4()), "state": "pending_approval"}])
            return original(sql, values)
        self.store.execute = execute
        path = "/api/admin/records?dataset=bookings&limit=10"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers={"Authorization": "Bearer staff"}).status_code, 200)
        self.assertIn("tenant_id=%s", seen[0][0])
        self.assertEqual(seen[0][1], ("company", 10))
        self.assertEqual(self.client.get("/api/admin/records?dataset=other",
                                         headers={"Authorization": "Bearer staff"}).status_code, 422)
        self.store.roles[self.staff.subject] = "viewer"
        self.assertEqual(self.client.get(path, headers={"Authorization": "Bearer staff"}).status_code, 403)

    def test_guest_request_is_owned_pending_and_only_staff_can_create_event(self):
        self.assertEqual(self.client.post("/api/bookings/session",headers=HEADERS).status_code,200)
        self.assertEqual(self.client.get("/api/calendar/resources").status_code,200)
        created = self.client.post("/api/bookings/proposals",headers=HEADERS,json=self.body)
        self.assertEqual(created.status_code,201)
        booking_id = created.json()["id"]
        submitted = self.client.post(f"/api/bookings/{booking_id}/confirm",headers=HEADERS,json={"confirmed":True})
        self.assertEqual(submitted.json()["state"],"pending_approval")
        self.assertEqual(self.provider.writes,0)
        self.other.post("/api/bookings/session",headers=HEADERS)
        self.assertEqual(self.other.get("/api/bookings").json()["bookings"],[])
        self.assertEqual(self.other.post(f"/api/bookings/{booking_id}/cancel",headers=HEADERS,json={"confirmed":True}).status_code,404)
        for action in ("approve","deny"):
            self.assertEqual(self.client.post(f"/api/bookings/{booking_id}/{action}",headers=HEADERS,json={"confirmed":True}).status_code,401)
        queue = self.client.get("/api/bookings/review",headers={"Authorization":"Bearer staff"}).json()["bookings"]
        self.assertTrue(queue[0]["guest_contact"])
        self.assertEqual(queue[0]["requester_email"],"visitor@example.test")
        approved = self.client.post(f"/api/bookings/{booking_id}/approve",headers={**HEADERS,"Authorization":"Bearer staff"},json={"confirmed":True})
        self.assertEqual(approved.json()["state"],"confirmed")
        self.assertEqual(self.provider.writes,1)

    def test_single_submit_is_idempotent_and_keeps_staff_approval(self):
        self.client.post("/api/bookings/session",headers=HEADERS)
        body={**self.body,"confirmed":True}
        first=self.client.post("/api/bookings/requests",headers=HEADERS,json=body)
        self.assertEqual(first.status_code,201,first.text)
        self.assertEqual(first.json()["state"],"pending_approval")
        second=self.client.post("/api/bookings/requests",headers=HEADERS,json=body)
        self.assertEqual(second.json()["id"],first.json()["id"])
        self.assertEqual(self.provider.writes,0)
        self.assertEqual(self.other.post("/api/bookings/requests",headers=HEADERS,json=body).status_code,401)

    def test_calendar_events_are_staff_only(self):
        self.client.post("/api/bookings/session",headers=HEADERS)
        path=f"/api/calendar/resources/{self.body['resource_id']}/events"
        body={"starts_at":self.body["starts_at"],"ends_at":self.body["ends_at"]}
        self.assertEqual(self.client.post(path,headers=HEADERS,json=body).status_code,401)
        self.provider.events=Mock(return_value=[{"id":"test-event","title":"Synthetic"}])
        result=self.client.post(path,headers={**HEADERS,"Authorization":"Bearer staff"},json=body)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["events"][0]["id"],"test-event")

    def test_booking_cookie_does_not_enable_company_access_or_uploads(self):
        self.client.post("/api/bookings/session",headers=HEADERS)
        for path in ("/api/access/me","/api/access/members","/api/bookings/review"):
            self.assertEqual(self.client.get(path).status_code,401)
        response = self.client.post("/api/upload",headers=HEADERS,files={"file":("guest.txt",b"private","text/plain")})
        self.assertEqual(response.status_code,401)

    def test_contact_required_and_csrf_and_rate_limits_enforced(self):
        self.assertEqual(self.client.post("/api/bookings/session").status_code,403)
        self.client.post("/api/bookings/session",headers=HEADERS)
        body = {k:v for k,v in self.body.items() if not k.startswith("requester_")}
        self.assertEqual(self.client.post("/api/bookings/proposals",headers=HEADERS,json=body).status_code,422)
        self.assertEqual(self.client.post("/api/bookings/proposals",json=self.body).status_code,403)
        self.store.limited = True
        self.assertEqual(self.client.post("/api/bookings/proposals",headers=HEADERS,json=self.body).status_code,429)
