"""Read-only checks; never sends sign-in email or creates Calendar events.

Run from the repository: python tools/check_company_integrations.py
Optionally pass --calendar-id <dedicated-calendar-id> to check that resource.
Credentials are read privately from .env; response bodies/tokens are never printed.
"""

import argparse
from datetime import UTC, datetime, timedelta

import httpx
from dotenv import load_dotenv

from gsme_rag.hosted.calendar_provider import CalendarUnavailable, GoogleCalendar
from gsme_rag.hosted.supabase import SupabaseAuth


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calendar-id", default="primary")
    args = parser.parse_args()
    load_dotenv(".env")
    auth, calendar = SupabaseAuth(), GoogleCalendar()
    with httpx.Client(timeout=20, follow_redirects=False) as client:
        for label, url, headers in (
            ("production_readiness", "https://gsme-muse.onrender.com/health/ready", {}),
            ("supabase_settings", auth.url + "/auth/v1/settings", {"apikey": auth.key}),
        ):
            if label == "supabase_settings" and not auth.enabled:
                print(label, "not_configured")
                continue
            try:
                response = client.get(url, headers=headers)
                print(label, "HTTP", response.status_code)
                if response.status_code == 200:
                    data = response.json()
                    if label == "production_readiness":
                        print("readiness_checks", {k: data.get("checks", {}).get(k) for k in ("postgres", "qdrant", "files")})
                    else:
                        print("email_enabled", data.get("external", {}).get("email"),
                              "disable_signup", data.get("disable_signup"))
            except (httpx.HTTPError, ValueError) as error:
                print(label, type(error).__name__)
        if not calendar.enabled:
            print("calendar_refresh not_configured")
            return
        try:
            response = client.post("https://oauth2.googleapis.com/token", data={
                "client_id": calendar.client_id, "client_secret": calendar.client_secret,
                "refresh_token": calendar.refresh_token, "grant_type": "refresh_token"})
            print("calendar_refresh HTTP", response.status_code)
            data = response.json()
            if response.status_code != 200:
                code = data.get("error")
                print("calendar_authorization", code if code in {"invalid_grant", "invalid_client", "unauthorized_client", "access_denied"} else "rejected")
                return
            calendar._token = data["access_token"]
            import time
            calendar._expiry = time.monotonic() + 60
            start = datetime.now(UTC) + timedelta(days=2)
            busy = calendar.busy(args.calendar_id, start, start + timedelta(hours=1))
            print("calendar_freebusy accepted; busy_intervals", len(busy))
        except (httpx.HTTPError, ValueError, KeyError, CalendarUnavailable) as error:
            print("calendar_check", type(error).__name__)


if __name__ == "__main__":
    main()
