"""Optional browser check of company sign-in and explicit booking confirmation.

Set GSME_TEST_BROWSER=yes; uses installed Edge and synthetic intercepted APIs.
No Google, Supabase, email, database or LLM requests leave the browser.
"""

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import TestCase, skipUnless
from urllib.parse import urlsplit
from uuid import uuid4


@skipUnless(os.getenv("GSME_TEST_BROWSER") == "yes", "Opt-in browser test needs Playwright and Edge")
class CompanyBrowserTests(TestCase):
    def test_long_panels_close_without_scrolling_back_on_desktop_and_mobile(self):
        from playwright.sync_api import sync_playwright, expect
        web=Path(__file__).parents[1]/"src/gsme_rag/hosted/web"
        version=str(uuid4())
        errors=[]
        stale_admin=False
        signouts=[]
        Path("validation/ui-improvements").mkdir(parents=True,exist_ok=True)
        def handler(route):
            nonlocal stale_admin
            path=urlsplit(route.request.url).path
            if path=="/":
                html=(web/"index.html").read_text(encoding="utf-8")
                if "admin_fixture=1" in route.request.url:
                    html=html.replace("</head>",'<meta name="gsme-admin-signin" content="1" data-main-origin="http://localhost"></head>')
                return route.fulfill(content_type="text/html",body=html)
            if path=="/api/auth/logout":
                signouts.append(path);stale_admin=False
                return route.fulfill(content_type="application/json",body='{"message":"Signed out"}')
            if path.startswith("/assets/"):
                return route.fulfill(content_type="text/css" if path.endswith("css") else "application/javascript",
                                     body=(web/Path(path).name).read_text(encoding="utf-8"))
            data={
                "/api/config":{"private_uploads_enabled":True,"guest_uploads_enabled":True,
                               "uploads_enabled":True,"auth_provider":"supabase"},
                "/api/session":{"status":"ready"},
                "/api/auth/session":{"signed_in":stale_admin,"role":"admin" if stale_admin else None,
                                     "email":"previous-admin@example.test" if stale_admin else None},
                "/api/chats":{"chats":[],"history_enabled":True},
                "/api/documents":{"documents":[{"version_id":version,"document_id":version,
                    "source_file":"Shared handbook.docx","document_class":"document","state":"indexed",
                    "indexed":True,"owned":False}],"signed_in":False,"has_more":False},
                "/api/preview/"+version:{"kind":"text","filename":"Shared handbook.docx",
                    "text":"Shared reference paragraph.\n"*400},
            }
            if path not in data:
                raise AssertionError("Unexpected browser request: "+path)
            route.fulfill(content_type="application/json",body=json.dumps(data[path]))
        with sync_playwright() as p:
            browser=p.chromium.launch(channel="msedge",headless=True)
            try:
                for width,height in ((1280,800),(390,700)):
                    page=browser.new_page(viewport={"width":width,"height":height})
                    page.on("pageerror",lambda error:errors.append(str(error)))
                    page.route("**/*",handler)
                    page.goto("http://localhost/")
                    expect(page.locator("#send")).to_be_enabled()
                    if width<680:
                        page.locator("#open-sidebar").click()
                    page.get_by_role("button",name="Shared handbook.docx",exact=True).click()
                    preview=page.locator("#document-viewer")
                    expect(preview).to_be_visible()
                    preview.locator(".dialog-body").evaluate("node=>node.scrollTop=node.scrollHeight")
                    for control in (page.locator("#viewer-close"),preview.locator(".dialog-footer button")):
                        box=control.bounding_box()
                        self.assertGreaterEqual(box["y"],0)
                        self.assertLessEqual(box["y"]+box["height"],height)
                    page.screenshot(path=f"validation/ui-improvements/preview-{width}.png")
                    page.keyboard.press("Escape")
                    expect(preview).not_to_be_visible()
                    expect(page.locator("#viewer-text")).to_be_empty()
                    if width<680:
                        page.locator("#open-sidebar").click()
                    page.locator("#signin").click()
                    signin=page.locator("#company-signin")
                    expect(signin).to_be_visible()
                    page.locator("#signup-options summary").click()
                    signin.locator(".dialog-body").evaluate("node=>node.scrollTop=node.scrollHeight")
                    signin.locator(".dialog-footer button").click()
                    expect(signin).not_to_be_visible()
                    page.locator("#signin").click()
                    expect(signin).to_be_visible()
                    page.mouse.click(2,2)
                    expect(signin).not_to_be_visible()
                    self.assertLessEqual(page.evaluate("document.documentElement.scrollWidth"),width)
                    page.screenshot(path=f"validation/ui-improvements/chat-{width}.png")
                    page.close()
                stale_admin=True
                page=browser.new_page()
                page.on("pageerror",lambda error:errors.append(str(error)))
                page.route("**/*",handler)
                page.goto("http://localhost/?signin=1&admin_fixture=1")
                expect(page.locator("#company-signin")).to_be_visible()
                expect(page.locator("#admin-nav")).to_be_hidden()
                expect(page.locator("#account-status")).not_to_contain_text("previous-admin@example.test")
                self.assertEqual(len(signouts),1)
                page.close()
                self.assertFalse(errors,errors)
            finally:
                browser.close()

    def test_original_console_tabs_embed_company_operations_and_real_calendar_view(self):
        from playwright.sync_api import sync_playwright, expect
        base=Path(__file__).parents[1]/"src/gsme_rag"
        hosted=base/"hosted/web";operator=base/"storage/web"
        errors=[]
        def handler(route):
            path=urlsplit(route.request.url).path
            if path=="/":
                html=(operator/"index.html").read_text(encoding="utf-8").replace('data-company-operations="http://127.0.0.1:8020/admin"','data-company-operations="/company"')
                html=html.replace('<body ', '<body data-hosted-admin="true" ')
                html=html.replace('href="/assets/','href="/operator/assets/').replace('src="/assets/','src="/operator/assets/')
                return route.fulfill(content_type="text/html",body=html)
            if path=="/company":return route.fulfill(content_type="text/html",body=(hosted/"admin.html").read_text(encoding="utf-8"))
            if path.startswith(("/assets/","/operator/assets/")):
                folder=operator if path.startswith("/operator/") else hosted
                return route.fulfill(content_type="text/css" if path.endswith("css") else "application/javascript",body=(folder/Path(path).name).read_text(encoding="utf-8"))
            data={"/api/access/me":{"role":"admin","email":"admin@example.test"},
                  "/api/auth/session":{"signed_in":True,"role":"admin","email":"admin@example.test"},
                  "/api/calendar/resources":{"enabled":True,"resources":[{"id":"test","name":"Team","timezone":"Asia/Karachi"}]},
                  "/api/bookings/review":{"bookings":[]},"/api/bookings/manage":{"bookings":[]},"/api/access/members":{"members":[]},"/api/integrations/muse/schedules":{"enabled":False,"sources":[]},"/health/ready":{"checks":{"postgres":True}}}
            if path.endswith("/events"):
                start=datetime.fromisoformat(route.request.post_data_json["starts_at"].replace("Z","+00:00"))+timedelta(hours=10)
                result={"timezone":"Asia/Karachi","events":[{"title":"Synthetic calendar event","starts_at":start.isoformat(),"ends_at":(start+timedelta(hours=1)).isoformat()}]}
            else:result=data[path]
            route.fulfill(content_type="application/json",body=json.dumps(result))
        with sync_playwright() as p:
            browser=p.chromium.launch(channel="msedge",headless=True)
            try:
                page=browser.new_page();page.on("pageerror",lambda e:errors.append(str(e)));page.route("**/*",handler)
                page.goto("http://localhost/")
                expect(page.locator("#admin-account-label")).to_contain_text("admin@example.test")
                page.locator("#toggle-admin-navigation").click()
                expect(page.locator("#admin-navigation")).to_be_hidden()
                page.locator("#toggle-admin-navigation").click()
                expect(page.locator("#admin-navigation")).to_be_visible()
                page.locator("#tab-ops-calendar").click()
                expect(page.locator("#connection")).to_be_hidden()
                frame=page.frame_locator("#ops-calendar-frame")
                expect(frame.locator("#calendar-week")).to_contain_text("Synthetic calendar event")
                page.locator("#tab-ops-team").click()
                expect(page.frame_locator("#ops-team-frame").locator("#team")).to_be_visible()
                page.locator("#tab-documents").click()
                expect(page.locator("#panel-documents")).to_be_visible()
                expect(page.locator("#connection")).to_be_visible()
                page.locator("#connection > .section-close").click()
                self.assertFalse(page.locator("#connection").evaluate("node=>node.open"))
                page.locator("#connection > summary").click()
                page.locator("#collapse-sections").click()
                self.assertFalse(page.locator("#connection").evaluate("node=>node.open"))
                Path("validation/ui-improvements").mkdir(parents=True,exist_ok=True)
                page.screenshot(path="validation/ui-improvements/admin-desktop.png",full_page=True)
                self.assertFalse(errors,errors)
            finally:browser.close()

    def test_signin_proposal_confirmation_and_signout(self):
        from playwright.sync_api import sync_playwright, expect
        web = Path(__file__).parents[1] / "src/gsme_rag/hosted/web"
        resource_id, booking_id = str(uuid4()), str(uuid4())
        proposal = {}
        writes, errors = [], []
        signed_in = False
        role = "member"
        calendar_writes = []
        availability_denied = True
        availability_busy = False
        notifications_enabled = False
        calendar_resources = [{"id":resource_id, "name":"Test team", "timezone":"Asia/Karachi"}]

        def handler(route):
            nonlocal signed_in, availability_denied
            path = urlsplit(route.request.url).path
            data = None
            if path == "/":
                return route.fulfill(content_type="text/html", body=(web / "index.html").read_text(encoding="utf-8"))
            if path == "/admin":
                return route.fulfill(content_type="text/html", body=(web / "admin.html").read_text(encoding="utf-8"))
            if path in {"/assets/chat.css", "/assets/chat.js", "/assets/admin.css", "/assets/admin.js"}:
                return route.fulfill(content_type="text/css" if path.endswith("css") else "application/javascript",
                                     body=(web / Path(path).name).read_text(encoding="utf-8"))
            if path == "/health/ready":
                data = {"checks":{"postgres":True,"qdrant":True,"files":True}}
            elif path == "/api/config":
                data = dict(version="test", guest_uploads_enabled=True, uploads_enabled=True,
                            private_uploads_enabled=True, auth_provider="supabase", calendar_enabled=True,
                            guest_booking_requests_enabled=True)
            elif path == "/api/session":
                data = {"status":"ready"}
            elif path == "/api/bookings/session":
                data = {"status":"ready"}
            elif path == "/api/documents":
                data = {"documents":[], "has_more":False, "signed_in":signed_in, "browser_workspace":True}
            elif path == "/api/chats":
                data = {"chats":[], "history_enabled":True}
            elif path == "/api/auth/session":
                data = {"signed_in":signed_in,"role":role if signed_in else None,
                        "email":"synthetic@example.test" if signed_in else None}
            elif path == "/api/auth/password/signin":
                signed_in = True
                data = {"signed_in":True,"role":role}
            elif path == "/api/auth/password/setup":
                data = {"message":"Password saved. You can now sign in with your email and password."}
            elif path == "/api/auth/link":
                data = {"message":"Synthetic sign-in link sent"}
            elif path == "/api/auth/signup":
                data = {"message":"Check your email to verify your address."}
            elif path == "/api/auth/resend-confirmation":
                data = {"message":"A new confirmation email has been sent."}
            elif path == "/api/auth/password/recover":
                data = {"message":"A password reset link has been sent."}
            elif path == "/api/auth/logout":
                signed_in = False
                data = {"message":"Signed out"}
            elif path == "/api/access/me":
                data = {"subject":"supabase:"+str(uuid4()), "role":role}
            elif path == "/api/bookings/review":
                data = {"bookings":[b for b in proposal.values() if b["state"] == "pending_approval"]}
            elif path == "/api/bookings/manage":
                data = {"bookings":[b for b in proposal.values() if b["state"] == "confirmed"]}
            elif path == "/api/access/members":
                data = {"members":[]}
            elif path == "/api/integrations/muse/schedules":
                data = {"enabled":False,"sources":[]}
            elif path == "/api/calendar/resources":
                if route.request.method == "POST":
                    body = route.request.post_data_json
                    calendar_resources[:] = [{"id":resource_id,"name":body["name"],"timezone":body["timezone"]}]
                data = {"enabled":True, "notifications_enabled":notifications_enabled, "resources":calendar_resources}
            elif path.endswith("/availability"):
                if availability_denied:
                    availability_denied = False
                    return route.fulfill(status=403, content_type="application/json", body=json.dumps({"detail":"Permission check failed"}))
                data = {"available":not availability_busy}
            elif path == "/api/bookings":
                data = {"bookings":list(proposal.values())}
            elif path.endswith("/events"):
                data = {"timezone":"Asia/Karachi","events":[]}
            elif path == "/api/bookings/requests":
                body = route.request.post_data_json
                data = dict(body,id=booking_id,state="pending_approval",expires_at="2030-01-01T00:00:00Z")
                proposal[booking_id]=data
                writes.append({"confirmed":body["confirmed"]})
            elif path == "/api/bookings/proposals":
                body = route.request.post_data_json
                data = dict(body, id=booking_id, state="proposed", expires_at="2030-01-01T00:00:00Z")
                proposal[booking_id] = data
            elif path.endswith("/confirm"):
                writes.append(route.request.post_data_json)
                proposal[booking_id]["state"] = "pending_approval"
                data = proposal[booking_id]
            elif path.endswith("/approve") or path.endswith("/deny"):
                key = path.split("/")[-2]
                if path.endswith("/approve"):
                    calendar_writes.append(key)
                    proposal[key]["state"] = "confirmed"
                else:
                    proposal[key]["state"] = "denied"
                data = proposal[key]
            else:
                raise AssertionError("Unexpected browser request: " + path)
            route.fulfill(content_type="application/json", body=json.dumps(data))

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="msedge", headless=True)
            try:
                page = browser.new_page()
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.route("**/*", handler)
                page.goto("http://localhost/")
                expect(page.locator("#send")).to_be_enabled()
                page.goto("http://localhost/admin")
                expect(page.locator("#admin-gate")).to_be_visible()
                expect(page.locator("#admin-content")).to_be_hidden()
                expect(page.get_by_role("link", name="Sign in", exact=True)).to_have_attribute("href", "/?signin=1")
                page.get_by_role("link", name="Sign in", exact=True).click()
                expect(page.locator("#company-signin")).to_be_visible()
                page.locator("#close-company-signin").click()
                page.goto("http://localhost/")
                page.locator("#signin").click()
                page.locator("#signup-options summary").click()
                page.locator("#signup-email").fill("synthetic@example.test")
                expect(page.locator("#password-email")).to_have_value("synthetic@example.test")
                expect(page.locator("#recover-email")).to_have_value("synthetic@example.test")
                expect(page.locator("#company-email")).to_have_value("synthetic@example.test")
                page.locator('[data-password-toggle="signin-password"]').click()
                expect(page.locator("#signin-password")).to_have_attribute("type", "text")
                expect(page.locator('[data-password-toggle="signin-password"]')).to_have_attribute("aria-pressed", "true")
                expect(page.locator('[data-password-toggle="signin-password"] .eye-closed')).to_be_visible()
                page.locator('[data-password-toggle="signin-password"]').click()
                expect(page.locator("#signin-password")).to_have_attribute("type", "password")
                expect(page.locator('[data-password-toggle="signin-password"] .eye-open')).to_be_visible()
                page.locator("#signup-password").fill("synthetic-password-123")
                page.locator("#signup-repeat-password").fill("synthetic-password-123")
                page.locator('[data-password-toggle="signup-password"]').click()
                expect(page.locator("#signup-password")).to_have_attribute("type", "text")
                expect(page.locator('[data-password-toggle="signup-password"] .eye-closed')).to_be_visible()
                page.locator('[data-password-toggle="signup-password"]').click()
                expect(page.locator("#signup-password")).to_have_attribute("type", "password")
                page.locator("#company-signup-form button[type=submit]").click()
                expect(page.locator("#company-signin-notice")).to_contain_text("verify")
                page.locator("#resend-confirmation").click()
                expect(page.locator("#company-signin-notice")).to_contain_text("confirmation")
                page.locator("#link-signin-options summary").click()
                expect(page.locator("#company-email")).to_have_value("synthetic@example.test")
                page.locator("#send-company-link").click()
                expect(page.locator("#company-signin-notice")).to_contain_text("sent")
                page.locator("#password-recover-options summary").click()
                expect(page.locator("#recover-email")).to_have_value("synthetic@example.test")
                page.locator("#password-recover-form button").click()
                expect(page.locator("#company-signin-notice")).to_contain_text("reset link")
                # Backend callback/security is exercised in test_magic_link.
                signed_in = True
                page.goto("http://localhost/?recovered=1#auth_success=password_reset")
                expect(page.locator("#account-dialog")).to_be_visible()
                expect(page.locator("#notice")).to_contain_text("Set your new password")
                page.locator("#setup-password").fill("synthetic-new-password")
                page.locator("#repeat-password").fill("synthetic-new-password")
                page.locator('[data-password-toggle="setup-password"]').click()
                expect(page.locator("#setup-password")).to_have_attribute("type", "text")
                expect(page.locator('[data-password-toggle="setup-password"] .eye-closed')).to_be_visible()
                page.locator('[data-password-toggle="setup-password"]').click()
                expect(page.locator("#setup-password")).to_have_attribute("type", "password")
                page.locator("#password-setup-form button[type=submit]").click()
                expect(page.locator("#account-notice")).to_contain_text("Password saved")
                expect(page.locator("#setup-password")).to_have_value("")
                page.locator("#close-account").click()
                page.goto("http://localhost/?returned=1#auth_success=verified")
                expect(page.locator("#signout")).to_be_visible()
                expect(page.locator("#notice")).to_contain_text("Email verified successfully")
                expect(page.locator("#account-status")).to_contain_text("synthetic@example.test")
                expect(page.locator("#admin-nav")).to_be_hidden()
                page.locator("#refresh").click()
                expect(page.locator("#admin-nav")).to_be_hidden()
                page.reload()
                expect(page.locator("#signout")).to_be_visible()
                page.locator("#question").fill("Book a meeting")
                page.locator("#question").press("Enter")
                expect(page.locator("#meeting-resource option")).to_have_count(1)
                page.locator("#booking-contact-name").fill("Synthetic member")
                page.locator("#booking-contact-email").fill("synthetic@example.test")
                page.locator("#meeting-title").fill("Test meeting")
                start = datetime.now(timezone.utc)+timedelta(days=2)
                page.locator("#meeting-start").fill(start.strftime("%Y-%m-%dT%H:%M"))
                page.locator("#meeting-end").fill((start+timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"))
                page.locator("#check-meeting").click()
                expect(page.locator("#meetings-notice")).to_contain_text("Permission check failed")
                expect(page.locator("#meeting-availability")).to_contain_text("Permission check failed")
                expect(page.locator("#meeting-availability")).to_have_class("meeting-feedback error")
                expect(page.locator("#signout")).to_be_visible()
                expect(page.locator("#meeting-title")).to_have_value("Test meeting")
                page.locator("#check-meeting").click()
                expect(page.locator("#meetings-notice")).to_contain_text("Available now")
                expect(page.locator("#meeting-availability")).to_contain_text("does not reserve")
                expect(page.locator("#meeting-availability")).to_contain_text(page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone"))
                expect(page.locator("#booking-email-help")).to_contain_text("not available right now")
                page.locator("#meeting-end").fill((start+timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"))
                expect(page.locator("#meeting-availability")).to_contain_text("Check availability again")
                availability_busy = True
                page.locator("#check-meeting").click()
                expect(page.locator("#meeting-availability")).to_contain_text("busy")
                expect(page.locator("#meeting-availability")).to_have_class("meeting-feedback error")
                availability_busy = False
                page.set_viewport_size({"width":390,"height":640})
                page.locator("#check-meeting").click()
                expect(page.locator("#meeting-availability")).to_contain_text("Available now")
                expect(page.locator("#meeting-availability")).to_have_class("meeting-feedback")
                expect(page.locator("#meeting-availability")).to_be_in_viewport()
                page.set_viewport_size({"width":1280,"height":900})
                page.locator("#meeting-form button[type=submit]").click()
                expect(page.locator("#meeting-proposal")).to_be_hidden()
                expect(page.locator("#my-bookings")).to_contain_text("Test meeting")
                expect(page.locator("#booking-alert")).to_contain_text("Request submitted")
                expect(page.locator("#meeting-receipt")).to_contain_text("not yet a confirmed meeting")
                expect(page.locator("#meetings-dialog")).to_be_visible()
                self.assertEqual(writes, [{"confirmed":True}])
                expect(page.locator("#my-bookings")).to_contain_text("Awaiting staff approval")
                page.reload()
                page.locator("#open-meetings").click()
                expect(page.locator("#my-bookings")).to_contain_text("Test meeting")
                expect(page.locator("#my-bookings")).to_contain_text("Awaiting staff approval")
                page.locator("#close-meetings").click()
                self.assertFalse(calendar_writes)
                denied_id = str(uuid4())
                proposal[denied_id] = {**proposal[booking_id], "id":denied_id, "title":"Denied request"}
                calendar_resources.clear()
                role = "admin"
                page.reload()
                expect(page.locator("#signout")).to_be_visible()
                page.locator("#open-meetings").click()
                page.locator("#admin-portal-link").click()
                expect(page.locator("#admin-content")).to_be_visible()
                expect(page.locator("#calendar-connection")).to_contain_text("One more step")
                page.locator("#resource-name").fill("GSME team")
                page.locator("#resource-calendar").fill("test@group.calendar.google.com")
                page.locator("#resource-form button").click()
                expect(page.locator("#admin-notice")).to_contain_text("Calendar saved")
                expect(page.locator("#calendar-list")).to_contain_text("GSME team")
                page.on("dialog", lambda dialog: dialog.accept())
                page.get_by_role("button", name="Approve", exact=True).first.click()
                expect(page.locator("#admin-notice")).to_contain_text("Approved and confirmed")
                page.get_by_role("button", name="Deny", exact=True).click()
                expect(page.locator("#admin-notice")).to_contain_text("Request denied")
                self.assertEqual(calendar_writes,[booking_id])
                self.assertEqual(proposal[denied_id]["state"],"denied")
                page.clock.install()
                page.goto("http://localhost/")
                expect(page.locator("#signout")).to_be_visible()
                page.clock.fast_forward(31000)
                expect(page.locator("#booking-alert")).to_contain_text("Denied request: Denied")
                page.locator("#open-meetings").click()
                expect(page.locator("#my-bookings")).to_contain_text("Confirmed")
                expect(page.locator("#booking-alert")).to_contain_text("Denied request: Denied")
                page.locator("#close-meetings").click()
                page.locator("#signout").click()
                expect(page.locator("#my-bookings")).to_be_empty()
                expect(page.locator("#booking-alert")).to_be_hidden()
                expect(page.locator("#booking-update-list")).to_be_empty()
                expect(page.locator("#meeting-title")).to_have_value("")
                expect(page.locator("#meeting-receipt")).to_be_hidden()
                notifications_enabled = True
                page.locator("#open-meetings").click()
                expect(page.locator("#guest-booking-contact")).to_be_visible()
                expect(page.locator("#booking-guest-help")).to_contain_text("No account needed")
                expect(page.locator("#booking-email-help")).to_contain_text("emails are enabled")
                page.locator("#booking-contact-name").fill("Guest visitor")
                page.locator("#booking-contact-email").fill("visitor@example.test")
                page.locator("#meeting-title").fill("Guest discussion")
                page.locator("#meeting-start").fill(start.strftime("%Y-%m-%dT%H:%M"))
                page.locator("#meeting-end").fill((start+timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M"))
                page.locator("#meeting-form button[type=submit]").click()
                expect(page.locator("#meeting-proposal")).to_be_hidden()
                expect(page.locator("#messages")).to_contain_text("Request submitted: Guest discussion")
                expect(page.locator("#meeting-receipt")).to_contain_text("Keep using this browser")
                expect(page.locator("#meeting-receipt")).to_contain_text("Requested time:")
                expect(page.locator("#meetings-dialog")).to_be_visible()
                self.assertEqual(proposal[booking_id]["requester_email"],"visitor@example.test")
                self.assertEqual(proposal[booking_id]["state"],"pending_approval")
                self.assertEqual(calendar_writes,[booking_id])
                page.locator("#close-meetings").click()
                page.goto("http://localhost/?expired=1#error=access_denied&error_code=otp_expired&error_description=PRIVATE")
                expect(page.locator("#company-signin-notice")).to_contain_text("invalid, expired or already used")
                self.assertEqual(page.evaluate("location.hash"), "")
                self.assertNotIn("PRIVATE", page.locator("#company-signin-notice").inner_text())
                page.locator("#password-email").fill("synthetic@example.test")
                page.locator("#signin-password").fill("synthetic-password")
                page.locator('#password-signin-form button[type="submit"]').click()
                expect(page.locator("#account-status")).to_contain_text("Signed in to your account")
                page.reload()
                expect(page.locator("#account-status")).to_contain_text("Signed in to your account")
                # Only cited answers get the copy action; abstentions must not
                # look like verified answers in the conversation.
                page.evaluate("""() => {
                    Object.defineProperty(navigator, 'clipboard', {configurable: true,
                        value: {writeText: async value => { window.copiedAnswer = value; }}});
                    answerMessage({answer: {status: 'answered', text: 'Grounded reply [E1]'},
                        answer_sources: [{source_file: 'Test FAQ.pdf', passages: [{quote: 'Grounded reply',
                            references: [{source_id: 'E1', version_id: 'test-version', page_start: 1}]}]}]});
                    answerMessage({answer: {status: 'insufficient_evidence', text: 'Not enough evidence'},
                        answer_sources: []});
                }""")
                expect(page.locator(".answer-actions")).to_have_count(1)
                expect(page.locator(".answer-actions")).to_contain_text("1 cited passage")
                page.get_by_role("button", name="Copy answer with source references").click()
                self.assertEqual(page.evaluate("window.copiedAnswer"), "Grounded reply [E1]")
                self.assertFalse(errors, errors)
            finally:
                browser.close()
