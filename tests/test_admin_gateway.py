"""Independent admin deployment keeps original operator and company gates."""

import os
from unittest import TestCase
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from starlette.requests import Request

from gsme_rag.hosted.admin_gateway import create_admin_gateway_app
from gsme_rag.hosted.admin_boundary import trusted_admin_origin


ORIGIN = "https://admin.example.test"
CORE = "https://muse.example.test"
SECRET = "synthetic-admin-gateway-secret-32-characters"
TOKEN = "synthetic-original-operator-token-32-characters"


class AdminGatewayTests(TestCase):
    def test_switching_cookie_to_member_cannot_reuse_previous_admin_authorization(self):
        privileged=[]
        def handler(request):
            if request.url.path=="/api/access/me":
                role="admin" if "=administrator" in request.headers.get("cookie","") else "member"
                return httpx.Response(200,json={"signed_in":True,"role":role})
            privileged.append(request.url.path)
            return httpx.Response(200,stream=httpx.ByteStream(b'{"documents":[]}'),
                                  headers={"content-type":"application/json"})
        with patch.dict(os.environ,{"GSME_ADMIN_AUTH_MODE":"supabase"}), \
                TestClient(self.app(handler),base_url=ORIGIN) as client:
            path="/operator/api/library"
            self.assertEqual(client.get(path,headers={"Cookie":"__Host-gsme_company=administrator"}).status_code,200)
            member=client.get(path,headers={"Cookie":"__Host-gsme_company=member"},follow_redirects=False)
            self.assertEqual(member.status_code,403)
            self.assertIn("Admin access",member.json()["detail"])
            self.assertEqual(client.get("/operator/admin",headers={"Cookie":"__Host-gsme_company=member"},
                                        follow_redirects=False).status_code,303)
        self.assertEqual(privileged,[path])

    def app(self, handler):
        return create_admin_gateway_app("core:10000",ORIGIN,CORE,SECRET,TOKEN,
                                        transport=httpx.MockTransport(handler))

    def test_original_console_and_operations_share_core_without_operator_role_upgrade(self):
        seen=[]
        def handler(r):
            seen.append(r)
            return httpx.Response(200,stream=httpx.ByteStream(b"ok"),headers={
                "set-cookie":"__Host-gsme_company=opaque; Secure; HttpOnly; Path=/"})
        with TestClient(self.app(handler),base_url=ORIGIN) as client:
            self.assertEqual(client.get("/").status_code,401)
            self.assertEqual(client.get("/health/live").status_code,200)
            client.auth=("operator",TOKEN)
            page=client.get("/")
            self.assertEqual(page.status_code,200)
            self.assertIn('id="tab-documents"',page.text)
            self.assertIn('id="tab-ops-calendar"',page.text)
            self.assertIn('data-company-operations="/company"',page.text)
            self.assertFalse(seen)
            self.assertEqual(client.get("/operator/assets/console.js").status_code,200)
            client.get("/operator/api/library")
            self.assertEqual(seen[-1].url.path,"/operator/api/library")
            self.assertTrue(seen[-1].headers["authorization"].startswith("Basic "))
            response=client.post("/api/bookings/test/approve",json={"confirmed":True},headers={
                "Origin":ORIGIN,"X-GSME-Session":"1","X-GSME-Admin-Gateway":"attacker"})
            self.assertEqual(response.status_code,200)
            self.assertNotIn("authorization",seen[-1].headers)
            self.assertEqual(seen[-1].headers["origin"],CORE)
            self.assertEqual(seen[-1].headers["x-gsme-admin-origin"],ORIGIN)
            self.assertEqual(seen[-1].headers["x-gsme-admin-gateway"],SECRET)
            self.assertIn("HttpOnly",response.headers["set-cookie"])
            self.assertEqual(client.post("/api/access/members",json={},headers={"Origin":"https://evil.test"}).status_code,403)
            page=client.get("/company?embedded=1")
            self.assertIn("/assets/admin.js",page.text)
            self.assertIn("frame-ancestors 'self'",page.headers["content-security-policy"])
            self.assertIn('id="company-signin"',client.get("/?signin=1").text)
            self.assertEqual(client.get("/internal/muse/schedules").status_code,404)

    def test_only_matching_gateway_secret_can_select_the_admin_callback_origin(self):
        def request(secret):
            return Request({"type":"http","headers":[(b"x-gsme-admin-origin",ORIGIN.encode()),
                (b"x-gsme-admin-gateway",secret.encode())]})
        with patch.dict(os.environ,{"GSME_ADMIN_ORIGIN":ORIGIN,"GSME_ADMIN_GATEWAY_SECRET":SECRET}):
            self.assertIsNone(trusted_admin_origin(request("forged")))
            self.assertEqual(trusted_admin_origin(request(SECRET)),ORIGIN)

    def test_member_is_sent_to_main_app_and_admin_signin_has_no_signup(self):
        def handler(request):
            self.assertEqual(request.url.path, "/api/access/me")
            return httpx.Response(200, json={"signed_in": True, "role": "member"})

        with patch.dict(os.environ, {"GSME_ADMIN_AUTH_MODE": "supabase"}):
            with TestClient(self.app(handler), base_url=ORIGIN) as client:
                response = client.get("/", follow_redirects=False)
                self.assertEqual(response.status_code, 303)
                self.assertEqual(response.headers["location"], CORE + "/?account=member&signin=1")
                signin = client.get("/?signin=1")
                self.assertEqual(signin.status_code, 200)
                self.assertIn('name="gsme-admin-signin"', signin.text)
                self.assertIn('<details id="signup-options" hidden>', signin.text)
                self.assertIn('href="' + CORE + '/?account=member&amp;signin=1"', signin.text)

    def test_admin_recovery_route_serves_password_setup_ui_instead_of_dashboard_redirect(self):
        def handler(request):
            self.assertEqual(request.url.path, "/api/access/me")
            return httpx.Response(200, json={"signed_in": True, "role": "admin"})

        with patch.dict(os.environ, {"GSME_ADMIN_AUTH_MODE": "supabase"}), \
                TestClient(self.app(handler), base_url=ORIGIN) as client:
            response = client.get("/?auth_recovery=1", follow_redirects=False)
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="password-setup-form"', response.text)
        self.assertIn('name="gsme-admin-signin"', response.text)
        self.assertNotIn("/operator/admin", response.headers.get("location", ""))

    def test_public_backend_or_missing_secrets_rejected(self):
        with self.assertRaises(ValueError):
            create_admin_gateway_app("public.example.test:10000",ORIGIN,CORE,SECRET,TOKEN)

    def test_basic_auth_proxy_does_not_shadow_base64_module(self):
        seen=[]
        def handler(request):
            seen.append(request)
            return httpx.Response(200, stream=httpx.ByteStream(b"ok"))
        with TestClient(self.app(handler),base_url=ORIGIN) as client:
            response=client.get("/operator/api/library",auth=("operator",TOKEN))
        self.assertEqual(response.status_code,200)
        self.assertEqual(seen[0].headers["authorization"], "Basic " + __import__("base64").b64encode(
            ("operator:"+TOKEN).encode()).decode())
