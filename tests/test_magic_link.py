
"""PKCE/session and transport checks using synthetic identities; no email sent."""

import os
from base64 import urlsafe_b64encode
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

import httpx
import psycopg
from fastapi.testclient import TestClient

from gsme_rag.hosted.access import Principal
from gsme_rag.hosted.app import HostedSettings, create_hosted_app
from gsme_rag.hosted.identity import IdentityUnavailable, InvalidIdentity
from gsme_rag.hosted.supabase import PasswordPolicyError, SignInRateLimited, SupabaseAuth
from gsme_rag.storage.config import Settings

ORIGIN = "https://muse.example.test"
HEADERS = {"Origin": ORIGIN, "X-GSME-Session": "1"}


class SessionStore:
    def __init__(self):
        self.sessions, self.roles = {}, {}
        self.last_checks = {}
        self.profiles = {}
        self.limited = False

    @contextmanager
    def connect(self):
        yield self

    def execute(self, sql, params=()):
        sql = " ".join(sql.split())
        row = None

        if sql.startswith("INSERT INTO hosted_request_limits"):
            row = None if self.limited else {"requests": 1}

        elif sql.startswith("DELETE FROM hosted_request_limits"):
            pass

        elif sql.startswith("SELECT role FROM company_members"):
            role = self.roles.get(params[1])
            row = {"role": role} if role else None

        elif sql.startswith("INSERT INTO company_members"):
            _, subject = params
            self.roles.setdefault(subject, "member")

        elif sql.startswith("INSERT INTO hosted_company_sessions"):
            digest, tenant, subject, email, display_name = params
            self.sessions[digest] = (tenant, subject)
            self.profiles[digest] = {"email":email,"display_name":display_name}
            self.last_checks[digest] = datetime.now(timezone.utc)

        elif sql.startswith("INSERT INTO company_action_audit"):
            pass

        elif sql.startswith("SELECT subject,email,display_name FROM hosted_company_sessions"):
            tenant, digest = params
            entry = self.sessions.get(digest)
            row = {"subject": entry[1],**self.profiles.get(digest,{})} if entry and entry[0] == tenant else None

        elif sql.startswith("SELECT last_auth_check_at FROM hosted_company_sessions"):
            tenant, digest = params
            row = {
                "last_auth_check_at": self.last_checks[digest]
            } if self.sessions.get(digest, (None,))[0] == tenant else None

        elif sql.startswith("UPDATE hosted_company_sessions SET last_auth_check_at"):
            self.last_checks[params[1]] = datetime.now(timezone.utc)

        elif sql.startswith("DELETE FROM hosted_company_sessions WHERE tenant_id"):
            self.sessions.pop(params[1], None)
            self.last_checks.pop(params[1], None)

        elif sql.startswith("DELETE FROM hosted_company_sessions WHERE expires_at"):
            pass

        else:
            raise AssertionError(sql)

        return Mock(fetchone=lambda: row)


class MagicLinkSessionTests(TestCase):
    def test_verified_account_labels_survive_session_requests_without_granting_admin(self):
        self.auth.sign_in_password.return_value = Principal(
            self.subject, "verified@example.test", "Synthetic User")
        response = self.client.post("/api/auth/password/signin", headers=HEADERS,
            json={"email":"entered@example.test","password":"synthetic-password-123"})
        self.assertEqual(response.status_code,200)
        for path in ("/api/auth/session","/api/access/me"):
            profile=self.client.get(path).json()
            self.assertEqual(profile["email"],"verified@example.test")
            self.assertEqual(profile["display_name"],"Synthetic User")
            self.assertEqual(profile["role"],"member")
        self.assertEqual(self.client.get("/api/calendar/setup-status").status_code,403)

    def test_main_app_checks_member_role_before_redirecting_to_separate_admin_session(self):
        self.auth.sign_in_password.return_value=Principal(self.subject)
        self.client.post("/api/auth/password/signin",headers=HEADERS,
            json={"email":"member@example.test","password":"synthetic-password-123"})
        with patch.dict(os.environ,{"GSME_ADMIN_ORIGIN":"https://admin.example.test"}):
            denied=self.client.get("/admin")
            self.assertEqual(denied.status_code,403)
            self.assertNotIn("location",denied.headers)
            self.store.roles[self.subject]="admin"
            allowed=self.client.get("/admin")
        self.assertEqual(allowed.status_code,303)
        self.assertEqual(allowed.headers["location"],"https://admin.example.test/?signin=1")

    def setUp(self):
        self.store = SessionStore()
        self.subject = "supabase:" + str(uuid4())
        self.store.roles[self.subject] = "member"
        self.auth = Mock(enabled=True)
        self.auth.exchange.return_value = Principal(self.subject)

        self.app = create_hosted_app(
            Settings("unused", "unused", Path("data")),
            hosted=HostedSettings(origin=ORIGIN, guest_uploads=False),
            store=self.store,
            supabase_auth=self.auth,
            auto_worker=False,
        )

        self.client = TestClient(
            self.app,
            base_url=ORIGIN,
            follow_redirects=False,
        )
        self.addCleanup(self.client.close)

    def request_link(self):
        return self.client.post(
            "/api/auth/link",
            json={"email": "invited@example.test"},
            headers=HEADERS,
        )

    def login(self):
        self.assertEqual(self.request_link().status_code, 200)
        return self.client.get("/api/auth/callback?code=single-use-code")

    def test_password_signup_sends_confirmation_and_waits_for_verification(self):
        body = {"email": "new@example.test", "password": "synthetic-password-123"}
        self.assertEqual(self.client.post("/api/auth/signup", json=body).status_code, 403)
        self.assertEqual(self.client.post("/api/auth/signup", json={**body, "password": "short"},
                                          headers=HEADERS).status_code, 422)
        response = self.client.post("/api/auth/signup", json=body, headers=HEADERS)
        self.assertEqual(response.status_code, 200)
        self.assertIn("verify", response.json()["message"])
        self.assertFalse(self.store.sessions)
        verifier = self.client.cookies.get("__Host-gsme_pkce")
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.auth.sign_up_password.assert_called_once_with(
            body["email"], body["password"], ORIGIN + "/api/auth/callback", challenge)

    def test_confirmation_token_hash_creates_session_and_member_without_pkce_cookie(self):
        self.store.roles.clear()
        self.auth.verify_token_hash.return_value = Principal(self.subject)
        response = self.client.get("/api/auth/callback?token_hash=" + "a" * 48 + "&type=email")
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/#auth_success=verified")
        self.auth.verify_token_hash.assert_called_once_with("a" * 48, "email")
        self.assertEqual(self.store.roles[self.subject], "member")
        self.assertTrue(self.client.get("/api/auth/session").json()["signed_in"])
        self.auth.sign_in_password.return_value = Principal(self.subject)
        signed_in = self.client.post("/api/auth/password/signin", headers=HEADERS,
                                     json={"email": "new@example.test", "password": "synthetic-password-123"})
        self.assertEqual(signed_in.status_code, 200)
        self.assertEqual(signed_in.json()["role"], "member")
        self.assertEqual(len(self.store.roles), 1)

    def test_recovery_link_opens_password_setup_and_resend_is_separate(self):
        resend = self.client.post("/api/auth/resend-confirmation", headers=HEADERS,
                                  json={"email": "new@example.test"})
        self.assertEqual(resend.status_code, 200)
        self.auth.resend_confirmation.assert_called_once_with("new@example.test", ORIGIN + "/api/auth/callback")
        recover = self.client.post("/api/auth/password/recover", headers=HEADERS,
                                   json={"email": "new@example.test"})
        self.assertEqual(recover.status_code, 200)
        self.auth.recover_password.assert_called_once_with("new@example.test", ORIGIN + "/api/auth/callback")
        self.auth.verify_token_hash.return_value = Principal(self.subject)
        callback = self.client.get("/api/auth/callback?token_hash=" + "b" * 48 + "&type=recovery")
        self.assertEqual(callback.headers["location"], "/#auth_success=password_reset")
        self.auth.bind_password_setup.assert_called_once()
        self.assertEqual(self.client.post("/api/auth/password/setup", headers=HEADERS,
                                          json={"password": "synthetic-new-password"}).status_code, 200)

    def test_admin_can_send_reset_link_but_cannot_set_users_password(self):
        self.store.roles[self.subject] = "admin"
        self.login()
        response = self.client.post(
            "/api/admin/accounts/password/recover",
            headers=HEADERS,
            json={"email": "help@example.test"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("account holder must open it and choose their own new password", response.json()["message"])
        self.auth.recover_password.assert_called_once_with(
            "help@example.test", ORIGIN + "/api/auth/callback"
        )

    def test_member_cannot_trigger_another_users_password_reset(self):
        self.login()
        response = self.client.post(
            "/api/admin/accounts/password/recover",
            headers=HEADERS,
            json={"email": "help@example.test"},
        )
        self.assertEqual(response.status_code, 403)
        self.auth.recover_password.assert_not_called()

    def test_admin_gateway_recovery_returns_to_password_setup_ui(self):
        admin = "https://admin.example.test"
        secret = "synthetic-trusted-admin-gateway-32-characters"
        self.auth.verify_token_hash.return_value = Principal(self.subject)
        with patch.dict(os.environ, {"GSME_ADMIN_ORIGIN": admin, "GSME_ADMIN_GATEWAY_SECRET": secret}):
            response = self.client.get("/api/auth/callback?token_hash=" + "b" * 48 + "&type=recovery",
                headers={**HEADERS, "X-GSME-Admin-Origin": admin, "X-GSME-Admin-Gateway": secret})
        self.assertEqual(response.headers["location"], "/?auth_recovery=1#auth_success=password_reset")

    def test_recovery_to_password_login_uses_one_auth_project_and_creates_session(self):
        uid = str(uuid4())
        email = "recovered@example.test"
        state = {"password": "old-synthetic-password"}
        self.store.roles.clear()
        with patch.dict(os.environ, {"GSME_SUPABASE_URL": "https://example.supabase.co",
                                  "GSME_SUPABASE_PUBLISHABLE_KEY": "synthetic"}):
            auth = SupabaseAuth()

        def fake_request(method, path, *, token=None, body=None):
            if (method, path) == ("POST", "verify"):
                self.assertEqual(body, {"token_hash": "b" * 48, "type": "recovery"})
                return {"access_token": "recovery-token"}
            if (method, path) == ("GET", "user"):
                self.assertIn(token, {"recovery-token", "password-token"})
                return {"id": uid, "email_confirmed_at": "verified", "email": email}
            if (method, path) == ("PUT", "user"):
                self.assertEqual(token, "recovery-token")
                state["password"] = body["password"]
                return {"id": uid, "email_confirmed_at": "verified", "email": email}
            if (method, path) == ("POST", "token?grant_type=password"):
                if body != {"email": email, "password": state["password"]}:
                    raise InvalidIdentity("invalid credentials")
                return {"access_token": "password-token"}
            raise AssertionError((method, path))

        with patch.object(auth, "_request", side_effect=fake_request):
            app = create_hosted_app(
                Settings("unused", "unused", Path("data")),
                hosted=HostedSettings(origin=ORIGIN, guest_uploads=False),
                store=self.store, supabase_auth=auth, auto_worker=False,
            )
            with TestClient(app, base_url=ORIGIN, follow_redirects=False) as recovery_client:
                callback = recovery_client.get("/api/auth/callback?token_hash=" + "b" * 48 + "&type=recovery")
                self.assertEqual(callback.headers["location"], "/#auth_success=password_reset")
                self.assertEqual(self.store.roles["supabase:" + uid], "member")
                saved = recovery_client.post("/api/auth/password/setup", headers=HEADERS,
                                             json={"password": "new-synthetic-password-123"})
                self.assertEqual(saved.status_code, 200)
                self.assertIn("Password saved", saved.json()["message"])
            # A fresh browser has no recovery cookie; password login must stand alone.
            with TestClient(app, base_url=ORIGIN, follow_redirects=False) as fresh_client:
                signed_in = fresh_client.post("/api/auth/password/signin", headers=HEADERS,
                                              json={"email": email, "password": "new-synthetic-password-123"})
                self.assertEqual(signed_in.status_code, 200)
                self.assertEqual(signed_in.json()["role"], "member")
                self.assertTrue(fresh_client.get("/api/auth/session").json()["signed_in"])

    def test_failed_password_update_never_claims_success(self):
        self.login()
        self.auth.set_password.side_effect = IdentityUnavailable("upstream did not confirm")
        result = self.client.post("/api/auth/password/setup", headers=HEADERS,
                                  json={"password": "new-synthetic-password-123"})
        self.assertEqual(result.status_code, 503)
        self.assertNotIn("saved", result.json()["detail"].lower())
        self.assertIn("fresh reset link", result.json()["detail"])

    def test_invalid_expired_and_reused_hashes_fail_without_new_session(self):
        for query in ("token_hash=short&type=email", "token_hash=" + "a" * 48 + "&type=invite",
                      "token_hash=" + "a" * 48 + "&type=email&code=also-present"):
            response = self.client.get("/api/auth/callback?" + query)
            self.assertEqual(response.headers["location"], "/#auth_error=invalid_link")
        self.auth.verify_token_hash.assert_not_called()
        self.auth.verify_token_hash.side_effect = InvalidIdentity("already used or expired")
        response = self.client.get("/api/auth/callback?token_hash=" + "a" * 48 + "&type=email")
        self.assertEqual(response.headers["location"], "/#auth_error=invalid_link")
        self.assertFalse(self.store.sessions)

    def test_repeated_confirmation_does_not_replace_existing_session(self):
        self.auth.verify_token_hash.return_value = Principal(self.subject)
        url = "/api/auth/callback?token_hash=" + "d" * 48 + "&type=email"
        self.assertEqual(self.client.get(url).headers["location"], "/#auth_success=verified")
        existing = self.client.cookies.get("__Host-gsme_company")
        self.auth.verify_token_hash.side_effect = InvalidIdentity("already used")
        self.assertEqual(self.client.get(url).headers["location"], "/#auth_error=invalid_link")
        self.assertEqual(self.client.cookies.get("__Host-gsme_company"), existing)
        self.assertTrue(self.client.get("/api/auth/session").json()["signed_in"])

    def test_signup_and_resend_rate_limits_are_reported_without_user_creation(self):
        self.auth.sign_up_password.side_effect = SignInRateLimited(120)
        response = self.client.post("/api/auth/signup", headers=HEADERS,
                                    json={"email": "new@example.test", "password": "synthetic-password-123"})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "120")
        self.assertFalse(self.store.sessions)
        self.auth.resend_confirmation.side_effect = SignInRateLimited(90)
        response = self.client.post("/api/auth/resend-confirmation", headers=HEADERS,
                                    json={"email": "new@example.test"})
        self.assertEqual(response.status_code, 429)

    def test_weak_password_has_actionable_error(self):
        self.auth.sign_up_password.side_effect = PasswordPolicyError("weak password")
        response = self.client.post("/api/auth/signup", headers=HEADERS,
                                    json={"email": "new@example.test", "password": "synthetic-password-123"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("stronger password", response.json()["detail"])
        self.auth.sign_up_password.side_effect = None
        self.login()
        self.auth.set_password.side_effect = PasswordPolicyError("weak password")
        setup = self.client.post("/api/auth/password/setup", headers=HEADERS,
                                 json={"password": "synthetic-new-password"})
        self.assertEqual(setup.status_code, 400)
        self.assertIn("fresh reset link", setup.json()["detail"])

    def test_email_domain_does_not_grant_admin_at_confirmation(self):
        self.store.roles.clear()
        self.auth.verify_token_hash.return_value = Principal(self.subject)
        with patch.dict(os.environ, {"GSME_COMPANY_ADMIN_SUBJECTS": "supabase:" + str(uuid4())}):
            response = self.client.get("/api/auth/callback?token_hash=" + "c" * 48 + "&type=email")
            self.assertEqual(response.headers["location"], "/#auth_success=verified")
            self.assertEqual(self.client.get("/api/auth/session").json()["role"], "member")

    def test_session_status_survives_application_recreation(self):
        self.assertFalse(
            self.client.get("/api/auth/session").json()["signed_in"]
        )

        self.login()
        token = self.client.cookies.get("__Host-gsme_company")

        app = create_hosted_app(
            Settings("unused", "unused", Path("data")),
            hosted=HostedSettings(origin=ORIGIN, guest_uploads=False),
            store=self.store,
            supabase_auth=self.auth,
            auto_worker=False,
        )

        with TestClient(app, base_url=ORIGIN) as reloaded:
            reloaded.cookies.set("__Host-gsme_company", token)
            status = reloaded.get("/api/auth/session")

            self.assertTrue(status.json()["signed_in"])
            self.assertEqual(
                status.json()["session_lifetime_seconds"],
                604800,
            )
            self.assertEqual(status.json()["role"], "member")

        self.assertEqual(self.auth.exchange.call_count, 1)

    def test_existing_session_rechecks_supabase_and_revokes_removed_account(self):
        self.login()
        token = self.client.cookies.get("__Host-gsme_company")
        digest = sha256(token.encode()).hexdigest()

        self.auth.admin_key = "synthetic-server-only-key"

        self.store.last_checks[digest] = (
            datetime.now(timezone.utc) - timedelta(minutes=6)
        )

        self.assertTrue(
            self.client.get("/api/auth/session").json()["signed_in"]
        )

        self.auth.recheck_subject.assert_called_once_with(self.subject)

        self.store.last_checks[digest] = (
            datetime.now(timezone.utc) - timedelta(minutes=6)
        )
        self.auth.recheck_subject.side_effect = InvalidIdentity("removed")

        response = self.client.get("/api/auth/session")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["signed_in"])
        self.assertNotIn(digest, self.store.sessions)

    def test_password_login_creates_same_secure_session_and_rechecks_membership(self):
        self.auth.sign_in_password.return_value = Principal(self.subject)

        body = {
            "email": "invited@example.test",
            "password": "synthetic-password",
        }

        self.assertEqual(
            self.client.post(
                "/api/auth/password/signin",
                json=body,
            ).status_code,
            403,
        )

        response = self.client.post(
            "/api/auth/password/signin",
            json=body,
            headers=HEADERS,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("Secure", response.headers["set-cookie"])
        self.assertTrue(
            self.client.get("/api/auth/session").json()["signed_in"]
        )

        self.store.roles[self.subject] = "disabled"

        self.assertEqual(
            self.client.post(
                "/api/auth/password/signin",
                json=body,
                headers=HEADERS,
            ).status_code,
            403,
        )

    def test_password_setup_requires_session_recent_verification_and_origin(self):
        body = {"password": "synthetic-new-password"}

        self.assertEqual(
            self.client.post(
                "/api/auth/password/setup",
                json=body,
                headers=HEADERS,
            ).status_code,
            401,
        )

        self.login()

        self.assertEqual(
            self.client.post(
                "/api/auth/password/setup",
                json=body,
            ).status_code,
            403,
        )

        self.auth.set_password.side_effect = InvalidIdentity("expired proof")

        self.assertEqual(
            self.client.post(
                "/api/auth/password/setup",
                json=body,
                headers=HEADERS,
            ).status_code,
            409,
        )

        self.auth.set_password.side_effect = None

        self.assertEqual(
            self.client.post(
                "/api/auth/password/setup",
                json=body,
                headers=HEADERS,
            ).status_code,
            200,
        )

    def test_only_trusted_admin_gateway_changes_magic_link_callback_origin(self):
        admin = "https://admin.example.test"
        secret = "synthetic-trusted-admin-gateway-32-characters"

        with patch.dict(
            os.environ,
            {
                "GSME_ADMIN_ORIGIN": admin,
                "GSME_ADMIN_GATEWAY_SECRET": secret,
            },
        ):
            headers = {
                **HEADERS,
                "X-GSME-Admin-Origin": admin,
                "X-GSME-Admin-Gateway": "forged",
            }

            self.client.post(
                "/api/auth/link",
                json={"email": "invited@example.test"},
                headers=headers,
            )

            self.assertEqual(
                self.auth.send_link.call_args.args[1],
                ORIGIN + "/api/auth/callback",
            )

            headers["X-GSME-Admin-Gateway"] = secret

            self.client.post(
                "/api/auth/link",
                json={"email": "invited@example.test"},
                headers=headers,
            )

            self.assertEqual(
                self.auth.send_link.call_args.args[1],
                admin + "/api/auth/callback",
            )

    def test_browser_bound_pkce_creates_hashed_persistent_session_and_logout_revokes(self):
        self.assertEqual(self.request_link().status_code, 200)

        verifier = self.client.cookies.get("__Host-gsme_pkce")

        challenge = (
            urlsafe_b64encode(
                sha256(verifier.encode()).digest()
            )
            .rstrip(b"=")
            .decode()
        )

        self.auth.send_link.assert_called_once_with(
            "invited@example.test",
            ORIGIN + "/api/auth/callback",
            challenge,
        )

        callback = self.client.get(
            "/api/auth/callback?code=single-use-code"
        )

        self.assertEqual(
            callback.headers["location"],
            "/#auth_success=1",
        )

        self.auth.exchange.assert_called_once_with(
            "single-use-code",
            verifier,
        )

        token = self.client.cookies.get("__Host-gsme_company")

        self.assertNotIn(token, self.store.sessions)

        self.assertIn(
            sha256(token.encode()).hexdigest(),
            self.store.sessions,
        )

        cookie = callback.headers["set-cookie"]

        for flag in (
            "HttpOnly",
            "Secure",
            "SameSite=lax",
            "Max-Age=604800",
        ):
            self.assertIn(flag, cookie)

        self.assertNotIn("access_token", callback.text)
        self.assertIsNone(
            self.client.cookies.get("__Host-gsme_pkce")
        )

        for _ in range(2):
            me = self.client.get("/api/access/me")
            self.assertEqual(me.status_code, 200)
            self.assertEqual(me.json()["subject"], self.subject)

        self.assertEqual(
            self.client.post(
                "/api/auth/logout",
                headers=HEADERS,
            ).status_code,
            200,
        )

        self.assertFalse(self.store.sessions)

        self.client.cookies.set("__Host-gsme_company", token)

        self.assertEqual(
            self.client.get("/api/access/me").status_code,
            401,
        )

    def test_missing_verifier_and_replayed_callback_are_rejected(self):
        response = self.client.get(
            "/api/auth/callback?code=attacker-code"
        )

        self.assertEqual(
            response.headers["location"],
            "/#auth_error=invalid_link",
        )
        self.auth.exchange.assert_not_called()

        self.login()
        self.auth.exchange.reset_mock()

        response = self.client.get(
            "/api/auth/callback?code=single-use-code"
        )

        self.assertEqual(
            response.headers["location"],
            "/#auth_error=invalid_link",
        )
        self.auth.exchange.assert_not_called()

    def test_expired_invalid_and_used_codes_do_not_create_sessions(self):
        for reason in ("expired", "invalid", "already used"):
            self.request_link()
            self.auth.exchange.side_effect = InvalidIdentity(reason)

            response = self.client.get(
                "/api/auth/callback?code=bad"
            )

            self.assertEqual(
                response.headers["location"],
                "/#auth_error=invalid_link",
            )
            self.assertFalse(self.store.sessions)

    def test_new_verified_accounts_get_member_and_disabled_accounts_are_blocked(self):
        self.store.roles.clear()

        # A verified new account should receive ordinary Member access.
        response = self.login()

        self.assertEqual(
            response.headers["location"],
            "/#auth_success=1",
        )
        self.assertEqual(
            self.store.roles.get(self.subject),
            "member",
        )

        # An explicit disabled role must still revoke access.
        self.store.roles[self.subject] = "disabled"

        for path in (
            "/api/access/me",
            "/api/documents",
            "/api/bookings",
            "/api/access/members",
        ):
            self.assertEqual(
                self.client.get(path).status_code,
                403,
            )

    def test_viewer_cannot_upload_or_administrate_or_create_booking(self):
        self.store.roles[self.subject] = "viewer"
        self.login()

        self.assertEqual(
            self.client.get("/api/access/me").json()["role"],
            "viewer",
        )

        self.assertEqual(
            self.client.get("/api/access/members").status_code,
            403,
        )

        response = self.client.post(
            "/api/upload",
            headers=HEADERS,
            files={
                "file": (
                    "private.txt",
                    b"synthetic",
                    "text/plain",
                )
            },
        )

        self.assertEqual(response.status_code, 403)

    def test_csrf_protection_on_link_logout_and_company_writes(self):
        self.assertEqual(
            self.client.post(
                "/api/auth/link",
                json={"email": "a@example.test"},
            ).status_code,
            403,
        )

        self.login()

        self.assertEqual(
            self.client.post("/api/auth/logout").status_code,
            403,
        )

        self.assertEqual(
            self.client.post(
                "/api/auth/logout",
                headers={
                    **HEADERS,
                    "Origin": "https://evil.test",
                },
            ).status_code,
            403,
        )

        self.assertEqual(
            self.client.post(
                "/api/bookings/proposals",
                json={},
            ).status_code,
            403,
        )

    def test_provider_and_application_rate_limits_are_429(self):
        self.auth.send_link.side_effect = SignInRateLimited(123)

        response = self.request_link()

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "123")

        self.auth.send_link.side_effect = None
        self.store.limited = True

        self.assertEqual(
            self.request_link().status_code,
            429,
        )

    def test_unavailable_callback_is_sanitized(self):
        self.request_link()
        self.auth.exchange.side_effect = IdentityUnavailable(
            "private diagnostic"
        )

        response = self.client.get(
            "/api/auth/callback?code=bad"
        )

        self.assertEqual(
            response.headers["location"],
            "/#auth_error=unavailable",
        )
        self.assertNotIn("private", response.text)

    def test_session_storage_failure_has_safe_recovery_message(self):
        self.request_link()

        with patch(
            "gsme_rag.hosted.company_api.create_company_session",
            side_effect=psycopg.OperationalError("private database URL"),
        ):
            response = self.client.get(
                "/api/auth/callback?code=valid"
            )

        self.assertEqual(
            response.headers["location"],
            "/#auth_error=session",
        )
        self.assertNotIn("private", response.text)


class SupabaseTransportTests(TestCase):
    def setUp(self):
        with patch.dict(
            os.environ,
            {
                "GSME_SUPABASE_URL": "https://example.supabase.co",
                "GSME_SUPABASE_PUBLISHABLE_KEY": "synthetic",
            },
        ):
            self.auth = SupabaseAuth()

    def response(self, status, data=None, headers=None):
        return httpx.Response(
            status,
            json=data,
            headers=headers,
            request=httpx.Request(
                "POST",
                "https://example.supabase.co/auth/v1/otp",
            ),
        )

    def test_signup_resend_and_recovery_use_matching_supabase_endpoints(self):
        with patch.object(self.auth, "_request", return_value={}) as request:
            self.auth.sign_up_password("new@example.test", "synthetic-password-123", ORIGIN + "/api/auth/callback", "challenge")
            args, kwargs = request.call_args
            self.assertEqual(args, ("POST", "signup?redirect_to=" + ORIGIN.replace(":", "%3A").replace("/", "%2F") + "%2Fapi%2Fauth%2Fcallback"))
            self.assertEqual(kwargs["body"]["password"], "synthetic-password-123")
            self.assertEqual(kwargs["body"]["code_challenge_method"], "s256")
            self.auth.resend_confirmation("new@example.test", ORIGIN + "/api/auth/callback")
            self.assertEqual(request.call_args.args[0], "POST")
            self.assertTrue(request.call_args.args[1].startswith("resend?"))
            self.assertEqual(request.call_args.kwargs["body"]["type"], "signup")
            self.auth.recover_password("new@example.test", ORIGIN + "/api/auth/callback")
            self.assertTrue(request.call_args.args[1].startswith("recover?"))

    def test_token_hash_verification_rechecks_confirmed_user_and_supports_password_setup(self):
        uid = str(uuid4())
        principal = Principal("supabase:" + uid)
        with patch.object(self.auth, "_request", side_effect=[
            {"access_token": "synthetic-token", "user": {"id": "forged"}},
            {"id": uid, "email_confirmed_at": "now"},
        ]) as request:
            self.assertEqual(self.auth.verify_token_hash("synthetic-hash", "email"), principal)
            self.assertEqual(request.call_args_list[0].args, ("POST", "verify"))
            self.assertEqual(request.call_args_list[0].kwargs["body"],
                             {"token_hash": "synthetic-hash", "type": "email"})
        self.auth.bind_password_setup(principal, "opaque-session")
        with patch.object(self.auth, "_request", side_effect=[
            {"id": uid, "email_confirmed_at": "now"},
            {"id": uid, "email_confirmed_at": "now"},
        ]) as request:
            self.auth.set_password(principal, "synthetic-new-password", "opaque-session")
            self.assertEqual(request.call_args.args, ("PUT", "user"))
            self.assertEqual(request.call_args.kwargs["body"], {"password": "synthetic-new-password"})
        with self.assertRaises(InvalidIdentity):
            self.auth.verify_token_hash("synthetic-hash", "invite")

    def test_password_update_requires_verified_matching_supabase_user_response(self):
        uid = str(uuid4())
        principal = Principal("supabase:" + uid)
        for result in ({}, {"id": str(uuid4()), "email_confirmed_at": "now"},
                       {"id": uid}, {"id": uid, "email_confirmed_at": "now", "is_anonymous": True}):
            with self.subTest(result=result):
                with patch.object(self.auth, "_request", side_effect=[
                    {"access_token": "synthetic-recovery-token"},
                    {"id": uid, "email_confirmed_at": "now"},
                ]):
                    self.assertEqual(self.auth.verify_token_hash("synthetic-hash", "recovery"), principal)
                self.auth.bind_password_setup(principal, "opaque-session")
                with patch.object(self.auth, "_request", side_effect=[
                    {"id": uid, "email_confirmed_at": "now"}, result,
                ]):
                    with self.assertRaises(IdentityUnavailable):
                        self.auth.set_password(principal, "synthetic-new-password", "opaque-session")
                # Failed or unconfirmed updates do not leave a reusable reset proof.
                with self.assertRaises(InvalidIdentity):
                    self.auth.set_password(principal, "synthetic-new-password", "opaque-session")

    def test_unconfirmed_password_login_is_rejected(self):
        with patch.object(self.auth, "_request", side_effect=[
            {"access_token": "synthetic-token"}, {"id": str(uuid4())},
        ]):
            with self.assertRaises(InvalidIdentity):
                self.auth.sign_in_password("new@example.test", "synthetic-password-123")

    def test_supabase_password_policy_error_is_not_misclassified_as_expired_link(self):
        with patch("httpx.Client") as client:
            client.return_value.__enter__.return_value.request.return_value = self.response(
                422, {"code": "weak_password"})
            with self.assertRaises(PasswordPolicyError):
                self.auth._request("PUT", "user", token="synthetic", body={"password": "synthetic"})

    def test_supabase_email_rate_limit_code_preserves_cooldown(self):
        with patch("httpx.Client") as client:
            client.return_value.__enter__.return_value.request.return_value = self.response(
                400, {"code": "over_email_send_rate_limit"})
            with self.assertRaises(SignInRateLimited):
                self.auth._request("POST", "resend", body={"email": "new@example.test", "type": "signup"})

    def test_http_errors_and_redirects_are_classified(self):
        for status, exception in (
            (429, SignInRateLimited),
            (503, IdentityUnavailable),
            (303, IdentityUnavailable),
            (401, InvalidIdentity),
            (403, InvalidIdentity),
        ):
            with (
                self.subTest(status=status),
                patch("httpx.Client") as client,
            ):
                client.return_value.__enter__.return_value.request.return_value = (
                    self.response(status)
                )

                with self.assertRaises(exception):
                    self.auth._request(
                        "GET",
                        "user",
                        token="invalid",
                    )

    def test_admin_recheck_rejects_deleted_or_banned_user(self):
        uid = str(uuid4())
        self.auth.admin_key = "synthetic-server-only-key"

        with patch("httpx.Client") as client:
            client.return_value.__enter__.return_value.get.return_value = (
                self.response(
                    200,
                    {
                        "id": uid,
                        "email_confirmed_at": "verified",
                        "banned_until": None,
                    },
                )
            )

            self.auth.recheck_subject("supabase:" + uid)

            request = client.return_value.__enter__.return_value.get

            self.assertEqual(
                request.call_args.kwargs["headers"]["Authorization"],
                "Bearer synthetic-server-only-key",
            )

            request.return_value = self.response(404)

            with self.assertRaises(InvalidIdentity):
                self.auth.recheck_subject("supabase:" + uid)

            request.return_value = self.response(
                200,
                {
                    "id": uid,
                    "email_confirmed_at": "verified",
                    "banned_until": "2099-01-01T00:00:00Z",
                },
            )

            with self.assertRaises(InvalidIdentity):
                self.auth.recheck_subject("supabase:" + uid)

    def test_pkce_exchange_verifies_supabase_user_and_ignores_browser_email(self):
        uid = str(uuid4())

        with patch.object(
            self.auth,
            "_request",
            side_effect=[
                {
                    "access_token": "verified-token",
                    "user": {"id": "forged"},
                },
                {
                    "id": uid,
                    "email_confirmed_at": "now",
                },
            ],
        ) as request:
            self.assertEqual(
                self.auth.exchange("code", "verifier"),
                Principal("supabase:" + uid),
            )

            self.assertEqual(
                request.call_args.args,
                ("GET", "user"),
            )

            self.assertEqual(
                request.call_args.kwargs["token"],
                "verified-token",
            )

    def test_password_setup_proof_is_bound_to_session_and_consumed_once(self):
        uid = str(uuid4())
        principal = Principal("supabase:" + uid)

        with patch.object(
            self.auth,
            "_request",
            side_effect=[
                {"access_token": "test-token"},
                {
                    "id": uid,
                    "email_confirmed_at": "now",
                },
            ],
        ):
            self.auth.exchange("code", "verifier")

        self.auth.bind_password_setup(
            principal,
            "opaque-session",
        )

        with self.assertRaises(InvalidIdentity):
            self.auth.set_password(
                principal,
                "synthetic-new-password",
                "different-session",
            )

        with (
            patch.object(self.auth, "principal", return_value=principal),
            patch.object(self.auth, "_request", return_value={"id": uid, "email_confirmed_at": "now"}) as request,
        ):
            self.auth.set_password(
                principal,
                "synthetic-new-password",
                "opaque-session",
            )

            self.assertEqual(
                request.call_args.args,
                ("PUT", "user"),
            )

            with self.assertRaises(InvalidIdentity):
                self.auth.set_password(
                    principal,
                    "synthetic-new-password",
                    "opaque-session",
                )

    def test_unknown_email_response_does_not_enumerate_users(self):
        with patch.object(
            self.auth,
            "_request",
            side_effect=InvalidIdentity("unknown user"),
        ):
            self.assertIsNone(
                self.auth.send_link(
                    "unknown@example.test",
                    ORIGIN,
                    "challenge",
                )
            )

    def test_missing_configuration_fails_without_network(self):
        self.auth.key = ""

        with self.assertRaises(IdentityUnavailable):
            self.auth.send_link(
                "invited@example.test",
                ORIGIN,
                "challenge",
            )
