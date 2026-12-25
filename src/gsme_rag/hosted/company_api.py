"""Company read APIs and explicit command APIs share verified server identity."""

import re
import secrets
from datetime import datetime, timedelta
from base64 import urlsafe_b64encode
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from gsme_rag.observability import emit
from gsme_rag.schedules.sync import MuseScheduleSync, sync_mode
from gsme_rag.schedules.sync import enabled as muse_sync_enabled

from .admin_boundary import trusted_admin_origin
from .bookings import (
    BookingProposal,
    BookingReschedule,
    BookingService,
    ResourceInput,
    TimeWindow,
    public_booking,
)
from .booking_email import BookingEmailOutbox
from .identity import IdentityUnavailable, InvalidIdentity
from .roles import CompanyRoles
from .sessions import (
    SESSION_SECONDS,
    browser_principal,
    company_cookie,
    create_browser_session,
    create_company_session,
    delete_company_session,
)
from .supabase import PasswordPolicyError, SignInRateLimited


class CodeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class PasswordSignIn(CodeRequest):
    password: SecretStr = Field(min_length=1, max_length=256)


class PasswordSignup(CodeRequest):
    password: SecretStr = Field(min_length=12, max_length=256)


class PasswordSetup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: SecretStr = Field(min_length=12, max_length=256)


class MeetingRequest(BookingProposal):
    confirmed: Literal[True]


class CalendarView(BaseModel):
    model_config = ConfigDict(extra="forbid")
    starts_at: datetime
    ends_at: datetime


class RoleAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=8, max_length=200, pattern=r"^(google:|supabase:)[A-Za-z0-9-]+$")
    role: Literal["viewer", "member", "admin", "disabled"]


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmed: Literal[True]


def company_router(store, tenant, identity, provider, auth, rate, origin, guest_bookings=True):
    router = APIRouter(prefix="/api")
    roles, bookings = CompanyRoles(store, tenant), BookingService(store, tenant, provider)

    def reader(principal=Depends(identity)):
        roles.require(principal, "viewer", "member", "admin")
        return principal

    def admin(principal=Depends(identity)):
        roles.require(principal, "admin")
        return principal

    secure = origin.startswith("https:")
    cookie = company_cookie(origin)
    pkce_cookie = "__Host-gsme_pkce" if secure else "gsme_pkce"
    booking_cookie = "__Host-gsme_booking" if secure else "gsme_booking"

    def browser_write(request):
        if request.headers.get("origin") != origin or request.headers.get("x-gsme-session") != "1":
            raise HTTPException(403, "Same-origin browser sign-in required")

    def booking_reader(request: Request):
        if request.headers.get("authorization") or request.cookies.get(cookie):
            principal = identity(request)
            roles.require(principal, "viewer", "member", "admin")
            return principal
        if not guest_bookings:
            raise HTTPException(401, "Company sign-in required")
        principal = browser_principal(store, tenant, request.cookies.get(booking_cookie))
        if principal is None:
            raise HTTPException(401, "Open Meetings to start a private booking session")
        if request.method not in {"GET", "HEAD"}:
            browser_write(request)
        return principal

    def booking_member(request: Request, principal=Depends(booking_reader)):
        if principal.company_signed_in:
            roles.require(principal, "member", "admin")
        else:
            ip = request.client.host if request.client else "unknown"
            rate("guest-booking:" + ip, 5)
            rate("guest-booking-day:" + ip, 30, seconds=86400)
        rate("booking:" + principal.subject, 20)
        return principal

    @router.post("/bookings/session", tags=["Booking requests"])
    def booking_session(request: Request):
        browser_write(request)
        if not guest_bookings:
            raise HTTPException(403, "Guest meeting requests are disabled")
        rate("booking-session:" + (request.client.host if request.client else "unknown"), 5)
        token = request.cookies.get(booking_cookie)
        response = JSONResponse({"status":"ready", "message":"Guest contact details are unverified. Staff approval is required. Keep this browser's cookies to view your requests."})
        if browser_principal(store, tenant, token) is None:
            token = create_browser_session(store, tenant)
            response.set_cookie(booking_cookie, token, max_age=SESSION_SECONDS, httponly=True,
                                secure=secure, samesite="strict", path="/")
        return response

    def identity_call(call):
        try:
            return call()
        except SignInRateLimited as error:
            raise HTTPException(429, str(error), headers={"Retry-After": str(error.retry_after)}) from None
        except IdentityUnavailable as error:
            emit("auth.unavailable", reason=str(error))
            raise HTTPException(503, str(error)) from None
        except InvalidIdentity:
            raise HTTPException(401, "Sign-in link invalid or expired. Request a new link.") from None

    @router.post("/auth/code", tags=["Company sign-in"], include_in_schema=False)
    @router.post("/auth/link", tags=["Company sign-in"])
    def send_link(body: CodeRequest, request: Request):
        browser_write(request)
        rate("signin:" + (request.client.host if request.client else "unknown"), 5)
        rate("signin-email:" + sha256(body.email.strip().casefold().encode()).hexdigest(), 1)
        verifier = secrets.token_urlsafe(48)
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        identity_call(lambda: auth.send_link(body.email, (trusted_admin_origin(request) or origin) + "/api/auth/callback", challenge))
        response = JSONResponse({"message": "If this address is eligible, a sign-in link has been sent. Open the newest link in this browser."})
        response.set_cookie(pkce_cookie, verifier, max_age=3600, secure=secure, httponly=True, samesite="lax", path="/")
        return response

    @router.post("/auth/signup", tags=["Company sign-in"])
    def password_signup(body: PasswordSignup, request: Request):
        browser_write(request)
        rate("signup:" + (request.client.host if request.client else "unknown"), 5)
        rate("signup-email:" + sha256(body.email.strip().casefold().encode()).hexdigest(), 1)
        verifier = secrets.token_urlsafe(48)
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        redirect = (trusted_admin_origin(request) or origin) + "/api/auth/callback"
        try:
            auth.sign_up_password(body.email.strip(), body.password.get_secret_value(), redirect, challenge)
        except SignInRateLimited as error:
            raise HTTPException(429, "Too many confirmation emails. Wait before trying again.",
                                headers={"Retry-After": str(error.retry_after)}) from None
        except PasswordPolicyError:
            raise HTTPException(400, "Choose a stronger password that meets the account requirements.") from None
        except InvalidIdentity:
            raise HTTPException(400, "Registration could not be completed. Check the password requirements or use sign in if you already have an account.") from None
        except IdentityUnavailable:
            raise HTTPException(503, "Registration is temporarily unavailable. Try again later.") from None
        response = JSONResponse({"message": "Check your email to verify your address. Open the newest confirmation link; then you can sign in with your password."})
        response.set_cookie(pkce_cookie, verifier, max_age=3600, secure=secure, httponly=True,
                            samesite="lax", path="/")
        return response

    @router.post("/auth/resend-confirmation", tags=["Company sign-in"])
    def resend_confirmation(body: CodeRequest, request: Request):
        browser_write(request)
        rate("resend-confirmation:" + (request.client.host if request.client else "unknown"), 5)
        rate("resend-confirmation-email:" + sha256(body.email.strip().casefold().encode()).hexdigest(), 1)
        identity_call(lambda: auth.resend_confirmation(body.email.strip(),
                      (trusted_admin_origin(request) or origin) + "/api/auth/callback"))
        return {"message": "If this account is awaiting verification, a new confirmation email has been sent. Check your inbox before requesting another."}

    @router.post("/auth/password/recover", tags=["Company sign-in"])
    def password_recover(body: CodeRequest, request: Request):
        browser_write(request)
        rate("password-recover:" + (request.client.host if request.client else "unknown"), 5)
        rate("password-recover-email:" + sha256(body.email.strip().casefold().encode()).hexdigest(), 1)
        identity_call(lambda: auth.recover_password(body.email.strip(),
                      (trusted_admin_origin(request) or origin) + "/api/auth/callback"))
        return {"message": "If this address has an account, a password reset link has been sent. Open the newest link and set a new password."}

    @router.post("/admin/accounts/password/recover", tags=["Company administration"])
    def admin_password_recover(body: CodeRequest, request: Request, principal=Depends(admin)):
        """Let an admin initiate the normal user-owned Supabase recovery flow."""
        browser_write(request)
        email = body.email.strip()
        email_hash = sha256(email.casefold().encode()).hexdigest()
        rate("admin-password-recover:" + principal.subject, 5)
        rate("admin-password-recover-email:" + email_hash, 1)
        identity_call(lambda: auth.recover_password(
            email, (trusted_admin_origin(request) or origin) + "/api/auth/callback"))
        with store.connect() as db:
            db.execute(
                """INSERT INTO company_action_audit(tenant_id,actor_subject,action,target_id)
                   VALUES(%s,%s,%s,%s)""",
                (tenant, principal.subject, "account.password_recovery_requested", email_hash),
            )
        return {"message": "If the address belongs to an account, a password reset link has been sent. The account holder must open it and choose their own new password."}

    @router.get("/auth/callback", tags=["Company sign-in"])
    def callback(request: Request):
        rate("signin-callback:" + (request.client.host if request.client else "unknown"), 10)
        verifier = request.cookies.get(pkce_cookie, "")
        code = request.query_params.get("code", "")
        token_hash = request.query_params.get("token_hash", "")
        link_type = request.query_params.get("type", "")
        response = RedirectResponse("/#auth_error=invalid_link", status_code=303)
        try:
            if code and not token_hash:
                if not re.fullmatch(r"[A-Za-z0-9_-]{64}", verifier) or len(code) > 2048:
                    raise InvalidIdentity("Start sign-in in this browser and use the newest link")
                principal = auth.exchange(code, verifier)
            elif token_hash and not code and link_type in {"email", "recovery"}:
                if not re.fullmatch(r"[A-Za-z0-9_-]{20,2048}", token_hash):
                    raise InvalidIdentity("Invalid email verification link")
                principal = auth.verify_token_hash(token_hash, link_type)
            else:
                raise InvalidIdentity("Invalid email verification link")
            roles.ensure_default_member(principal)
            roles.require(principal, "viewer", "member", "admin")
            token = create_company_session(store, tenant, principal)
            auth.bind_password_setup(principal, token)
            delete_company_session(store, tenant, request.cookies.get(cookie))
            outcome = "password_reset" if link_type == "recovery" else ("verified" if token_hash else "1")
            admin_callback = trusted_admin_origin(request)
            return_to = "/?auth_recovery=1#auth_success=password_reset" if outcome == "password_reset" and admin_callback else "/#auth_success=" + outcome
            response = RedirectResponse(return_to, status_code=303)
            response.set_cookie(cookie, token, max_age=SESSION_SECONDS, secure=secure,
                                httponly=True, samesite="lax", path="/")
        except IdentityUnavailable:
            response = RedirectResponse("/#auth_error=unavailable", status_code=303)
        except InvalidIdentity:
            pass
        except psycopg.Error as error:
            emit("auth.session.unavailable", error_type=type(error).__name__)
            response = RedirectResponse("/#auth_error=session", status_code=303)
        except HTTPException as error:
            if error.status_code != 403:
                raise
            response = RedirectResponse("/#auth_error=membership", status_code=303)
        finally:
            response.delete_cookie(pkce_cookie, path="/", secure=secure, httponly=True, samesite="lax")
        return response

    @router.get("/auth/session", tags=["Company sign-in"])
    def session_status(request: Request):
        try:
            principal = identity(request)
        except HTTPException as error:
            if error.status_code != 401:
                raise
            response = JSONResponse({"signed_in":False,"expired":bool(request.cookies.get(cookie))})
            response.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="lax")
            return response
        signed_in = principal.company_signed_in
        return {"signed_in":signed_in,"role":roles.role(principal) if signed_in else None,
                "subject":principal.subject if signed_in else None,
                "email":principal.email if signed_in else None,
                "display_name":principal.display_name if signed_in else None,
                "session_lifetime_seconds":SESSION_SECONDS}

    @router.post("/auth/password/signin", tags=["Company sign-in"])
    def password_signin(body: PasswordSignIn, request: Request):
        browser_write(request)
        rate("password-signin:" + (request.client.host if request.client else "unknown"), 5)
        rate("password-email:" + sha256(body.email.strip().casefold().encode()).hexdigest(), 5)
        try:
            principal = auth.sign_in_password(body.email.strip(), body.password.get_secret_value())
        except SignInRateLimited as error:
            raise HTTPException(429,"Sign-in limit reached. Try again later.",headers={"Retry-After":str(error.retry_after)}) from None
        except InvalidIdentity:
            raise HTTPException(401,"Email or password could not be verified. You can also use a sign-in link.") from None
        except IdentityUnavailable:
            raise HTTPException(503,"Company sign-in is temporarily unavailable") from None
        roles.ensure_default_member(principal)
        roles.require(principal, "viewer", "member", "admin")
        token = create_company_session(store, tenant, principal)
        delete_company_session(store, tenant, request.cookies.get(cookie))
        response = JSONResponse({"signed_in":True,"role":roles.role(principal)})
        response.set_cookie(cookie,token,max_age=SESSION_SECONDS,secure=secure,httponly=True,samesite="lax",path="/")
        return response

    @router.post("/auth/password/setup", tags=["Company sign-in"])
    def password_setup(body: PasswordSetup, request: Request, principal=Depends(reader)):
        browser_write(request)
        rate("password-setup:"+principal.subject,5)
        try:
            auth.set_password(principal,body.password.get_secret_value(),request.cookies.get(cookie,""))
        except PasswordPolicyError:
            raise HTTPException(400,"Password rejected by the account policy. Choose a stronger password and request a fresh reset link.") from None
        except InvalidIdentity:
            raise HTTPException(409,"Use a new sign-in link, then set your password within five minutes.") from None
        except IdentityUnavailable:
            raise HTTPException(503,"The password change was not confirmed. Request a fresh reset link before trying again.") from None
        return {"message":"Password saved. You can now sign in with your email and password."}

    @router.post("/auth/logout", tags=["Company sign-in"])
    def logout(request: Request):
        browser_write(request)
        delete_company_session(store, tenant, request.cookies.get(cookie))
        response = JSONResponse({"message": "Signed out"})
        response.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="lax")
        response.delete_cookie(pkce_cookie, path="/", secure=secure, httponly=True, samesite="lax")
        return response

    @router.get("/access/me", tags=["Company access"])
    def me(principal=Depends(reader)):
        admin_key = getattr(auth, "admin_key", None)
        return {"subject": principal.subject, "role": roles.role(principal), "calendar_enabled": provider.enabled,
                "email":principal.email,"display_name":principal.display_name,
                "can_grant_admin": roles.can_grant_admin(principal),
                "supabase_recheck_configured": isinstance(admin_key, str) and bool(admin_key)}

    @router.get("/integrations/muse/schedules", tags=["Public source ingestion"])
    def schedule_source_status(principal=Depends(admin)):
        return {"enabled":muse_sync_enabled(),"sources":MuseScheduleSync(store,tenant).status()}

    @router.post("/integrations/muse/schedules/refresh", tags=["Public source ingestion"])
    def refresh_schedule_source(body: Confirmation,principal=Depends(admin)):
        rate("muse-sync:"+tenant,2)
        if not muse_sync_enabled():
            raise HTTPException(409,"Enable GSME_MUSE_SYNC_ENABLED after installing the browser dependency")
        if sync_mode() == "external":
            raise HTTPException(409,"Run the separate Muse source collector; this server does not open the website browser")
        return {"sources":MuseScheduleSync(store,tenant).refresh()}

    @router.get("/access/members", tags=["Company access"])
    def members(principal=Depends(admin)):
        with store.connect() as db:
            return {"members": db.execute("SELECT subject,role,updated_at FROM company_members WHERE tenant_id=%s ORDER BY subject LIMIT 500",
                                          (tenant,)).fetchall()}

    @router.get("/admin/records", tags=["Company administration"])
    def admin_records(dataset: Literal["bookings", "calendars", "members", "audit", "notifications", "cache"],
                      limit: int = Query(25, ge=1, le=100), principal=Depends(admin)):
        # Fixed, tenant-scoped reads keep the browser out of the SQL executor.
        queries = {
            "bookings": """SELECT id, title, starts_at, ends_at, state, requester_name,
                requester_email, request_note, shared_context, reviewed_by, created_at FROM calendar_bookings
                WHERE tenant_id=%s ORDER BY created_at DESC LIMIT %s""",
            "calendars": """SELECT id, name, timezone, active FROM booking_resources
                WHERE tenant_id=%s ORDER BY name LIMIT %s""",
            "members": """SELECT subject, role, updated_at FROM company_members
                WHERE tenant_id=%s ORDER BY updated_at DESC LIMIT %s""",
            "audit": """SELECT actor_subject, action, target_id, created_at FROM company_action_audit
                WHERE tenant_id=%s ORDER BY created_at DESC LIMIT %s""",
            "notifications": """SELECT booking_id,event_kind,recipient,attempts,delivered_at,next_attempt_at,created_at
                FROM booking_email_outbox WHERE tenant_id=%s ORDER BY created_at DESC LIMIT %s""",
            "cache": """SELECT left(cache_key,16) AS cache_key_prefix,expires_at
                FROM hosted_public_answer_cache WHERE tenant_id=%s AND expires_at>now()
                ORDER BY expires_at DESC LIMIT %s""",
        }
        with store.connect() as db:
            rows = db.execute(queries[dataset], (tenant, limit)).fetchall()
        return {"dataset": dataset, "rows": rows}

    @router.put("/access/members", tags=["Company access"])
    def assign_role(body: RoleAssignment, principal=Depends(admin)):
        roles.assign(principal, body.subject, body.role)
        return {"subject": body.subject, "role": body.role}

    # Read side never returns event titles, attendees or other users' bookings.
    @router.get("/calendar/resources", tags=["Calendar lookup"])
    def resources(principal=Depends(booking_reader)):
        with store.connect() as db:
            available = db.execute(
                "SELECT id,name,timezone FROM booking_resources WHERE tenant_id=%s AND active ORDER BY name LIMIT 100",
                (tenant,)).fetchall()
        return {"enabled":provider.enabled,"notifications_enabled":BookingEmailOutbox(store,tenant).enabled,
                "resources":available,"setup_status":"not_connected" if not provider.enabled else
                "ready" if available else "calendar_not_registered"}

    @router.get("/calendar/setup-status", tags=["Calendar administration"])
    def calendar_setup_status(principal=Depends(admin)):
        with store.connect() as db:
            counts = db.execute("""SELECT count(*) AS registered,
                count(*) FILTER(WHERE active) AS active FROM booking_resources WHERE tenant_id=%s""",
                (tenant,)).fetchone()
        return {"workspace":tenant,"credentials_configured":provider.enabled,**counts,
                "message":"Calendar registrations belong to this app database and workspace. "
                "Changing the database does not copy existing calendar registrations."}

    @router.post("/calendar/resources", tags=["Calendar administration"])
    def create_resource(body: ResourceInput, principal=Depends(admin)):
        with store.connect() as db:
            row = db.execute("""INSERT INTO booking_resources(id,tenant_id,name,calendar_id,timezone)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(tenant_id,calendar_id)
                DO UPDATE SET name=EXCLUDED.name,timezone=EXCLUDED.timezone,active=true
                RETURNING id,name,timezone""", (uuid4(), tenant, body.name, body.calendar_id, body.timezone)).fetchone()
            bookings._audit(db, principal, "resource.configured", row["id"])
            return row

    @router.post("/calendar/resources/{resource_id}/availability", tags=["Calendar lookup"])
    def availability(resource_id: UUID, body: TimeWindow, principal=Depends(booking_reader)):
        rate("calendar-read:" + principal.subject, 30)
        return bookings.availability(resource_id, body)

    @router.get("/bookings", tags=["Booking commands"])
    def own_bookings(principal=Depends(booking_reader)):
        with store.connect() as db:
            rows = db.execute("SELECT * FROM calendar_bookings WHERE tenant_id=%s AND owner_subject=%s ORDER BY created_at DESC LIMIT 100",
                              (tenant, principal.subject)).fetchall()
        return {"scope":principal.subject,"bookings": [public_booking(row) for row in rows]}

    @router.get("/bookings/review", tags=["Booking approval"])
    def review_queue(principal=Depends(admin)):
        with store.connect() as db:
            rows = db.execute("""SELECT * FROM calendar_bookings WHERE tenant_id=%s
                AND state IN ('pending_approval','creating') AND owner_subject<>%s
                ORDER BY created_at LIMIT 100""", (tenant, principal.subject)).fetchall()
        return {"bookings": [{**public_booking(row), "requester_name":row.get("requester_name"),
                              "requester_email":row.get("requester_email"),
                              "guest_contact":row["owner_subject"].startswith("guest:")} for row in rows]}

    @router.get("/bookings/manage", tags=["Calendar administration"])
    def manage_bookings(principal=Depends(admin)):
        with store.connect() as db:
            rows = db.execute("""SELECT * FROM calendar_bookings WHERE tenant_id=%s
                AND state IN ('confirmed','rescheduling','cancelling')
                AND (ends_at>=now() OR state IN ('rescheduling','cancelling'))
                ORDER BY starts_at ASC LIMIT 100""", (tenant,)).fetchall()
        return {"bookings": [{**public_booking(row), "requester_name": row.get("requester_name"),
                              "requester_email": row.get("requester_email"),
                              "reschedule_starts_at": row.get("reschedule_starts_at"),
                              "reschedule_ends_at": row.get("reschedule_ends_at"),
                              "guest_contact": row["owner_subject"].startswith("guest:")} for row in rows]}

    @router.post("/bookings/{booking_id}/reschedule", tags=["Calendar administration"])
    def reschedule(booking_id: UUID, body: BookingReschedule, principal=Depends(admin)):
        rate("booking-review:" + principal.subject, 20)
        return bookings.reschedule(principal, booking_id, body)

    @router.post("/bookings/{booking_id}/reschedule/abort", tags=["Calendar administration"])
    def abort_reschedule(booking_id: UUID, body: Confirmation, principal=Depends(admin)):
        rate("booking-review:" + principal.subject, 20)
        return bookings.abort_reschedule(principal, booking_id)

    @router.post("/bookings/{booking_id}/admin-cancel", tags=["Calendar administration"])
    def admin_cancel(booking_id: UUID, body: Confirmation, principal=Depends(admin)):
        rate("booking-review:" + principal.subject, 20)
        return bookings.cancel(principal, booking_id, as_admin=True)

    @router.post("/bookings/{booking_id}/approve", tags=["Booking approval"])
    def approve(booking_id: UUID, body: Confirmation, principal=Depends(admin)):
        rate("booking-review:" + principal.subject, 20)
        return bookings.approve(principal, booking_id)

    @router.post("/bookings/{booking_id}/deny", tags=["Booking approval"])
    def deny(booking_id: UUID, body: Confirmation, principal=Depends(admin)):
        rate("booking-review:" + principal.subject, 20)
        return bookings.deny(principal, booking_id)

    @router.post("/bookings/requests", tags=["Booking commands"], status_code=201)
    def submit_request(body: MeetingRequest, principal=Depends(booking_member)):
        proposal = bookings.propose(principal, BookingProposal.model_validate(body.model_dump(exclude={"confirmed"})))
        if proposal["state"] == "proposed":
            result = bookings.availability(body.resource_id, TimeWindow(starts_at=body.starts_at,ends_at=body.ends_at))
            if not result["available"]:
                raise HTTPException(409,"That time is no longer available. Choose another time.")
        return bookings.confirm(principal, proposal["id"])

    @router.post("/calendar/resources/{resource_id}/events", tags=["Calendar administration"])
    def calendar_events(resource_id: UUID, body: CalendarView, principal=Depends(admin)):
        if (body.starts_at.utcoffset() is None or body.ends_at.utcoffset() is None
                or not timedelta(0) < body.ends_at-body.starts_at <= timedelta(days=31)):
            raise HTTPException(422,"Choose a calendar range of up to 31 days with timezone offsets")
        rate("calendar-events:"+principal.subject,30)
        with store.connect() as db:
            resource = bookings._resource(db, resource_id)
        return {"timezone":resource["timezone"],"events":provider.events(resource["calendar_id"],body.starts_at,body.ends_at)}

    @router.post("/bookings/proposals", tags=["Booking commands"], status_code=201)
    def propose(body: BookingProposal, principal=Depends(booking_member)):
        return bookings.propose(principal, body)

    @router.post("/bookings/{booking_id}/confirm", tags=["Booking commands"])
    def confirm(booking_id: UUID, body: Confirmation, principal=Depends(booking_member)):
        return bookings.confirm(principal, booking_id)

    @router.post("/bookings/{booking_id}/cancel", tags=["Booking commands"])
    def cancel(booking_id: UUID, body: Confirmation, principal=Depends(booking_member)):
        return bookings.cancel(principal, booking_id)

    return router
