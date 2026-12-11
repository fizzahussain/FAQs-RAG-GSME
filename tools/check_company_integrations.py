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


def check_calendar(calendar, calendar_id):
    """Verify the selected auth mode with a read-only free/busy request."""
    print("calendar_auth_method", calendar.auth_method)
    if not calendar.enabled:
        print("calendar_check not_configured")
        return False
    try:
        start = datetime.now(UTC) + timedelta(days=2)
        busy = calendar.busy(calendar_id, start, start + timedelta(hours=1))
        print("calendar_freebusy accepted; busy_intervals", len(busy))
        return True
    except (httpx.HTTPError, ValueError, KeyError, CalendarUnavailable) as error:
        print("calendar_check", type(error).__name__)
        return False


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
        if not check_calendar(calendar, args.calendar_id):
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
