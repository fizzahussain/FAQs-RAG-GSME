"""Google Calendar transport, replaceable independently of search and booking rules."""

import os
from pathlib import Path
from datetime import datetime, timezone
from threading import Lock
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo
import time

import httpx

from gsme_rag.observability import emit


class CalendarUnavailable(RuntimeError):
    pass


class CalendarConflict(ValueError):
    pass


def parse_time(value):
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise CalendarUnavailable("Calendar returned an invalid time")
    return result.astimezone(timezone.utc)


class GoogleCalendar:
    """Google Calendar transport with service-account and OAuth credentials."""

    SERVICE_ACCOUNT_SCOPES = (
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/calendar.freebusy",
    )

    def __init__(self):
        self.service_account_file = os.getenv("GSME_CALENDAR_SERVICE_ACCOUNT_FILE", "").strip()
        self.client_id = os.getenv("GSME_CALENDAR_CLIENT_ID", "")
        self.client_secret = os.getenv("GSME_CALENDAR_CLIENT_SECRET", "")
        self.refresh_token = os.getenv("GSME_CALENDAR_REFRESH_TOKEN", "")
        token_file = os.getenv("GSME_CALENDAR_REFRESH_TOKEN_FILE", "").strip()
        if not self.service_account_file and not self.refresh_token and token_file:
            self.refresh_token = Path(token_file).read_text(encoding="utf-8").strip()
        self._token, self._expiry, self._lock = "", 0, Lock()
        self._service_credentials = None

    @property
    def auth_method(self):
        if self.service_account_file:
            return "service_account"
        if self.client_id and self.client_secret and self.refresh_token:
            return "oauth_refresh_token"
        return "not_configured"

    @property
    def enabled(self):
        # A configured service-account path selects that method even if its file
        # is missing or invalid; it must fail closed rather than use OAuth instead.
        return self.auth_method != "not_configured"

    def _access_token(self):
        if not self.enabled:
            raise CalendarUnavailable("Configure the booking calendar credentials")
        if self.service_account_file:
            return self._service_account_access_token()
        return self._oauth_access_token()

    def _service_account_access_token(self):
        """Refresh and reuse service-account credentials without logging secrets."""
        try:
            from google.auth.transport.requests import Request
            from google.oauth2 import service_account

            with self._lock:
                if self._service_credentials is None:
                    self._service_credentials = service_account.Credentials.from_service_account_file(
                        self.service_account_file,
                        scopes=self.SERVICE_ACCOUNT_SCOPES,
                    )
                credentials = self._service_credentials
                if not credentials.valid:
                    credentials.refresh(Request())
                if not credentials.token:
                    raise ValueError("Service-account refresh returned no token")
                return credentials.token
        except Exception as error:
            emit("calendar.auth.failed", method="service_account", error_type=type(error).__name__)
            raise CalendarUnavailable(
                "Calendar service-account authorization unavailable; check its secret file and permissions"
            ) from None

    def _oauth_access_token(self):
        """Existing OAuth refresh-token flow, used only when no service file is set."""
        with self._lock:
            if time.monotonic() < self._expiry:
                return self._token
            try:
                with httpx.Client(timeout=15, follow_redirects=False) as client:
                    result = client.post("https://oauth2.googleapis.com/token", data={
                        "client_id": self.client_id, "client_secret": self.client_secret,
                        "refresh_token": self.refresh_token, "grant_type": "refresh_token"})
                result.raise_for_status()
                body = result.json()
                self._token = body["access_token"]
                self._expiry = time.monotonic() + max(0, int(body.get("expires_in", 300)) - 60)
                return self._token
            except (httpx.HTTPError, ValueError, KeyError):
                raise CalendarUnavailable("Calendar authorization unavailable; operator must reconnect") from None

    def _request(self, method, path, *, body=None, missing=False):
        started = time.monotonic()
        operation = "availability" if path == "freeBusy" else method.lower() + "_event"
        try:
            with httpx.Client(timeout=20, follow_redirects=False) as client:
                result = client.request(method, "https://www.googleapis.com/calendar/v3/" + path,
                    headers={"Authorization": "Bearer " + self._access_token()}, json=body)
            emit("calendar.request.completed", operation=operation, status=result.status_code,
                 elapsed_ms=round((time.monotonic()-started)*1000, 2))
            if missing and result.status_code in {404, 410}:
                return None
            if result.status_code == 409:
                raise CalendarConflict("Calendar event already exists")
            if result.status_code == 401:
                with self._lock:
                    self._expiry = 0
                    if self._service_credentials is not None:
                        # google-auth's valid property then forces a refresh on
                        # the next call instead of reusing a rejected bearer.
                        self._service_credentials.token = None
                        self._service_credentials.expiry = None
            result.raise_for_status()
            data = result.json() if result.content else {}
            if not isinstance(data, dict):
                raise CalendarUnavailable("Invalid calendar response")
            return data
        except (httpx.HTTPError, ValueError) as error:
            if isinstance(error, CalendarConflict):
                raise
            emit("calendar.request.failed", operation=operation, error_type=type(error).__name__)
            raise CalendarUnavailable("Calendar request unavailable; retry this booking safely") from None

    def busy(self, calendar_id, start, end):
        data = self._request("POST", "freeBusy", body={"timeMin": start.isoformat(),
            "timeMax": end.isoformat(), "items": [{"id": calendar_id}]})
        entry = data.get("calendars", {}).get(calendar_id)
        if not isinstance(entry, dict) or entry.get("errors") or "busy" not in entry:
            raise CalendarUnavailable("Calendar availability could not be verified")
        try:
            return [(parse_time(p["start"]), parse_time(p["end"])) for p in entry["busy"]]
        except (TypeError, KeyError, ValueError):
            raise CalendarUnavailable("Invalid calendar availability response") from None

    def events(self, calendar_id, start, end):
        params = {"timeMin":start.isoformat(),"timeMax":end.isoformat(),
                  "singleEvents":"true","orderBy":"startTime","maxResults":250}
        events=[]
        for _ in range(4):
            data=self._request("GET",f"calendars/{quote(calendar_id,safe='')}/events?{urlencode(params)}")
            items=data.get("items",[])
            if not isinstance(items,list) or any(not isinstance(e,dict) for e in items):
                raise CalendarUnavailable("Invalid calendar event list")
            for e in items:
                if e.get("status")=="cancelled":continue
                begin=e.get("start",{}).get("dateTime") or e.get("start",{}).get("date")
                finish=e.get("end",{}).get("dateTime") or e.get("end",{}).get("date")
                if not isinstance(begin,str) or not isinstance(finish,str):
                    raise CalendarUnavailable("Calendar returned an event without dates")
                events.append({"id":str(e.get("id","")),"title":str(e.get("summary") or "Busy")[:500],
                               "starts_at":begin,"ends_at":finish})
            token=data.get("nextPageToken")
            if not token:return events
            params["pageToken"]=token
        raise CalendarUnavailable("Too many events for this calendar range. Choose a shorter range.")

    def get(self, calendar_id, event_id):
        return self._request("GET", f"calendars/{quote(calendar_id, safe='')}/events/{event_id}", missing=True)

    def busy_except(self, calendar_id, start, end, event_id, timezone_name="UTC"):
        """Check all visible events, excluding only this booking's own event.

        Free/busy does not identify which event occupies a slot. If event
        listing is incomplete or unavailable, events() fails closed.
        """
        for event in self.events(calendar_id, start, end):
            if event["id"] == event_id:
                continue
            begin = event["starts_at"]
            finish = event["ends_at"]
            zone = ZoneInfo(timezone_name)
            event_start = (datetime.fromisoformat(begin).replace(tzinfo=zone).astimezone(timezone.utc)
                           if len(begin) == 10 else parse_time(begin))
            event_end = (datetime.fromisoformat(finish).replace(tzinfo=zone).astimezone(timezone.utc)
                         if len(finish) == 10 else parse_time(finish))
            if event_start < end and event_end > start:
                return True
        return False

    def reschedule(self, resource, booking, start, end):
        return self._request("PATCH", f"calendars/{quote(resource['calendar_id'], safe='')}/events/{booking['event_id']}", body={
            "start": {"dateTime": start.isoformat(), "timeZone": resource["timezone"]},
            "end": {"dateTime": end.isoformat(), "timeZone": resource["timezone"]}})

    def create(self, resource, booking):
        return self._request("POST", f"calendars/{quote(resource['calendar_id'], safe='')}/events", body={
            "id": booking["event_id"], "summary": booking["title"], "visibility": "private",
            "transparency": "opaque", "start": {"dateTime": booking["starts_at"].isoformat(), "timeZone": resource["timezone"]},
            "end": {"dateTime": booking["ends_at"].isoformat(), "timeZone": resource["timezone"]},
            "extendedProperties": {"private": {"gsme_booking_id": str(booking["id"])}}})

    def cancel(self, calendar_id, event_id):
        self._request("DELETE", f"calendars/{quote(calendar_id, safe='')}/events/{event_id}", missing=True)
