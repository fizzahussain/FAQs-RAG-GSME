"""Supabase Auth adapter. The Auth server verifies tokens; metadata cannot grant roles."""

import os
import time
from datetime import datetime, timezone
from hashlib import sha256
from threading import Lock
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import httpx

from gsme_rag.observability import emit

from .access import Principal
from .identity import IdentityUnavailable, InvalidIdentity


class SignInRateLimited(IdentityUnavailable):
    def __init__(self, retry_after=3600):
        self.retry_after = retry_after
        super().__init__("Email sign-in limit reached. Wait before requesting another link.")


class PasswordPolicyError(InvalidIdentity):
    """Supabase rejected a new password under its project policy."""


class SupabaseAuth:
    def __init__(self):
        self._recent_tokens, self._token_lock = {}, Lock()
        self.url = os.getenv("GSME_SUPABASE_URL", "").rstrip("/")
        self.key = os.getenv("GSME_SUPABASE_PUBLISHABLE_KEY", "")
        self.admin_key = os.getenv("GSME_SUPABASE_SERVICE_ROLE_KEY", "")
        parsed = urlsplit(self.url)
        if self.url and (parsed.scheme != "https" or not parsed.hostname or parsed.path
                         or parsed.username or parsed.query or parsed.fragment):
            raise ValueError("Configure an HTTPS Supabase project origin")

    @property
    def enabled(self):
        return bool(self.url and self.key)

    def _request(self, method, path, *, token=None, body=None):
        if not self.enabled:
            raise IdentityUnavailable("Supabase Auth is not configured")
        headers = {"apikey": self.key}
        if token:
            headers["Authorization"] = "Bearer " + token
        try:
            with httpx.Client(timeout=10, follow_redirects=False) as client:
                result = client.request(method, self.url + "/auth/v1/" + path, headers=headers, json=body)
            emit("auth.supabase.response", operation=path.split("?")[0], status=result.status_code)
            if result.status_code == 429:
                retry = result.headers.get("Retry-After", "3600")
                raise SignInRateLimited(min(86400, max(1, int(retry))) if retry.isdigit() else 3600)
            if result.status_code >= 500:
                raise IdentityUnavailable("Sign-in service temporarily unavailable")
            if 300 <= result.status_code < 400:
                raise IdentityUnavailable("Unexpected sign-in service redirect")
            if result.status_code >= 400:
                code = ""
                try:
                    error_body = result.json()
                    if isinstance(error_body, dict):
                        code = error_body.get("error_code") or error_body.get("code", "")
                except ValueError:
                    pass
                if code in {"over_email_send_rate_limit", "over_request_rate_limit"}:
                    raise SignInRateLimited(3600)
                if code in {"weak_password", "same_password"} and (path.startswith("signup") or path == "user"):
                    raise PasswordPolicyError("Choose a stronger password that meets the account requirements and differs from your old password")
                if path.startswith("otp"):
                    # Do not disclose whether a particular email exists.
                    if code in {"email_address_not_authorized", "email_provider_disabled", "captcha_failed"}:
                        raise IdentityUnavailable("Email sign-in configuration needs operator attention")
                raise InvalidIdentity("Sign-in could not be verified")
            data = result.json()
            if not isinstance(data, dict):
                raise IdentityUnavailable("Invalid sign-in service response")
            return data
        except (httpx.HTTPError, ValueError) as error:
            if isinstance(error, InvalidIdentity):
                raise
            raise IdentityUnavailable("Sign-in service unavailable") from None

    def principal(self, token):
        if not token or len(token) > 16000:
            raise InvalidIdentity("Sign-in required")
        user = self._request("GET", "user", token=token)
        if not user.get("email_confirmed_at") or user.get("is_anonymous"):
            raise InvalidIdentity("Verified company sign-in required")
        try:
            subject = str(UUID(user["id"]))
        except (ValueError, KeyError, TypeError):
            raise InvalidIdentity("Invalid user identity") from None
        email = user.get("email")
        metadata = user.get("user_metadata")
        metadata = metadata if isinstance(metadata, dict) else {}
        name = metadata.get("full_name") or metadata.get("name")
        return Principal("supabase:" + subject,
                         email[:254] if isinstance(email, str) else None,
                         name[:120] if isinstance(name, str) else None)

    def recheck_subject(self, subject):
        """Check an existing app session against the current Supabase user record."""
        if not self.enabled or not self.admin_key:
            return
        try:
            user_id = str(UUID(subject.removeprefix("supabase:")))
        except (ValueError, TypeError):
            raise InvalidIdentity("Invalid company identity") from None
        if subject != "supabase:" + user_id:
            raise InvalidIdentity("Invalid company identity")
        headers = {"apikey": self.admin_key, "Authorization": "Bearer " + self.admin_key}
        try:
            with httpx.Client(timeout=5, follow_redirects=False, trust_env=False) as client:
                result = client.get(self.url + "/auth/v1/admin/users/" + user_id, headers=headers)
        except httpx.HTTPError:
            raise IdentityUnavailable("Company identity check is temporarily unavailable") from None
        if result.status_code == 404:
            raise InvalidIdentity("Company account no longer exists")
        if result.status_code != 200:
            raise IdentityUnavailable("Company identity check is temporarily unavailable")
        try:
            data = result.json()
            user = data.get("user", data)
            banned_until = user.get("banned_until")
            banned = banned_until and datetime.fromisoformat(banned_until.replace("Z", "+00:00")) > datetime.now(timezone.utc)
        except (ValueError, TypeError, AttributeError):
            raise IdentityUnavailable("Company identity check returned invalid data") from None
        if user.get("id") != user_id or not user.get("email_confirmed_at") or user.get("is_anonymous") or banned:
            raise InvalidIdentity("Company account is no longer active")

    def send_link(self, email, redirect, challenge):
        # Existing passwordless accounts can still get a link to set a password.
        # New accounts must use the password signup form instead.
        try:
            self._request("POST", "otp?" + urlencode({"redirect_to": redirect}),
                          body={"email": email, "create_user": False,
                                "code_challenge": challenge, "code_challenge_method": "s256"})
        except InvalidIdentity:
            # Keep the public response identical for addresses Auth cannot use.
            return

    def sign_up_password(self, email, password, redirect, challenge):
        return self._request("POST", "signup?" + urlencode({"redirect_to": redirect}),
                             body={"email": email, "password": password,
                                   "code_challenge": challenge, "code_challenge_method": "s256"})

    def resend_confirmation(self, email, redirect):
        try:
            self._request("POST", "resend?" + urlencode({"redirect_to": redirect}),
                          body={"email": email, "type": "signup"})
        except InvalidIdentity:
            # The public response must not disclose whether this address exists.
            return

    def recover_password(self, email, redirect):
        try:
            self._request("POST", "recover?" + urlencode({"redirect_to": redirect}),
                          body={"email": email})
        except InvalidIdentity:
            return

    def _verified_principal(self, result):
        token = result.get("access_token")
        if not token:
            raise InvalidIdentity("Email link expired or invalid")
        principal = self.principal(token)
        with self._token_lock:
            now = time.monotonic()
            self._recent_tokens = {k:v for k,v in self._recent_tokens.items() if v[0] > now}
            if len(self._recent_tokens) >= 128:
                self._recent_tokens.pop(next(iter(self._recent_tokens)))
            self._recent_tokens[principal.subject] = (now + 300, token)
        return principal

    def verify_token_hash(self, token_hash, link_type):
        if link_type not in {"email", "recovery"}:
            raise InvalidIdentity("Unsupported email link")
        result = self._request("POST", "verify", body={"token_hash": token_hash,
                                                       "type": link_type})
        return self._verified_principal(result)

    def exchange(self, code, verifier):
        result = self._request("POST", "token?grant_type=pkce",
                               body={"auth_code": code, "code_verifier": verifier})
        return self._verified_principal(result)


    def sign_in_password(self, email, password):
        result = self._request("POST", "token?grant_type=password", body={"email":email,"password":password})
        return self.principal(result.get("access_token"))

    def bind_password_setup(self, principal, session_token):
        with self._token_lock:
            item = self._recent_tokens.get(principal.subject)
            if item:
                self._recent_tokens[principal.subject] = (*item[:2], sha256(session_token.encode()).hexdigest())

    def set_password(self, principal, password, session_token):
        # A seven-day application cookie alone cannot set a password. Require
        # fresh Supabase verification; keep its token only in memory for 5 min.
        with self._token_lock:
            item = self._recent_tokens.get(principal.subject)
            if item and len(item) == 3 and item[2] == sha256((session_token or "").encode()).hexdigest():
                self._recent_tokens.pop(principal.subject, None)
            else:
                item = None
        if not item or item[0] <= time.monotonic():
            raise InvalidIdentity("Use a new magic link before setting a password")
        token = item[1]
        if self.principal(token) != principal:
            raise InvalidIdentity("Recent identity does not match")
        updated = self._request("PUT", "user", token=token, body={"password":password})
        # GoTrue returns the updated user, not a session. A 2xx response with
        # an empty or unrelated body must never become a success message.
        if (updated.get("id") != principal.subject.removeprefix("supabase:")
                or not updated.get("email_confirmed_at") or updated.get("is_anonymous")):
            raise IdentityUnavailable("Password update was not confirmed by the sign-in service")
