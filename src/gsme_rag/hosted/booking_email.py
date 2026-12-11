"""Separate, optional SMTP transport for booking updates (not Supabase Auth mail)."""

from email.message import EmailMessage
import os
import re
import smtplib
import ssl
from uuid import uuid4

from gsme_rag.observability import emit


def queue_booking_email(db, tenant, row, kind):
    """Queue only after a real state transition, in the same DB transaction."""
    address = (row.get("requester_email") or "").strip()
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", address):
        return
    messages = {
        "confirmed": "Your meeting was confirmed in Google Calendar.",
        "denied": "Your meeting request was not approved. Please choose another time or contact the team.",
        "rescheduled": "Your meeting time was changed by the team.",
        "cancelled": "Your meeting was cancelled by the team.",
        "cancelled_by_you": "Your meeting cancellation is complete.",
    }
    if kind not in messages:
        return
    body = (f"{messages[kind]}\n\nMeeting: {row['title']}\n"
            f"Start (UTC): {row['starts_at'].isoformat()}\n"
            f"End (UTC): {row['ends_at'].isoformat()}\n\n"
            "Open GSME Muse to see the current status. This email does not reserve tapeout capacity.")
    db.execute("""INSERT INTO booking_email_outbox(id,tenant_id,booking_id,event_kind,recipient,subject,body)
        VALUES(%s,%s,%s,%s,%s,%s,%s)""",
        (uuid4(), tenant, row["id"], kind, address, "GSME Muse meeting update", body))


class BookingEmailOutbox:
    def __init__(self, store, tenant):
        self.store, self.tenant = store, tenant
        self.host = os.getenv("GSME_NOTIFICATION_SMTP_HOST", "").strip()
        port = os.getenv("GSME_NOTIFICATION_SMTP_PORT", "587")
        self.port = int(port) if port.isdigit() else 0
        self.username = os.getenv("GSME_NOTIFICATION_SMTP_USERNAME", "").strip()
        self.password = os.getenv("GSME_NOTIFICATION_SMTP_PASSWORD", "")
        self.sender = os.getenv("GSME_NOTIFICATION_FROM_EMAIL", "").strip()
        self.sender_name = os.getenv("GSME_NOTIFICATION_FROM_NAME", "GSME Muse").strip()

    @property
    def enabled(self):
        return bool(self.host and self.username and self.password and self.sender
                    and self.port in {465, 587}
                    and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", self.sender)
                    and "\n" not in self.sender_name and "\r" not in self.sender_name)

    def _send(self, row):
        message = EmailMessage()
        message["From"] = f"{self.sender_name} <{self.sender}>"
        message["To"] = row["recipient"]
        message["Subject"] = row["subject"]
        message.set_content(row["body"])
        context = ssl.create_default_context()
        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port, timeout=15, context=context) as smtp:
                smtp.login(self.username, self.password)
                smtp.send_message(message)
        else:
            with smtplib.SMTP(self.host, self.port, timeout=15) as smtp:
                smtp.starttls(context=context)
                smtp.login(self.username, self.password)
                smtp.send_message(message)

    def deliver_due(self):
        if not self.enabled:
            return 0
        with self.store.connect() as db:
            rows = db.execute("""WITH claimed AS (
                SELECT id FROM booking_email_outbox WHERE tenant_id=%s AND delivered_at IS NULL
                  AND next_attempt_at<=now() AND (locked_until IS NULL OR locked_until<now())
                ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 10)
                UPDATE booking_email_outbox o SET locked_until=now()+interval '90 seconds',attempts=attempts+1
                FROM claimed WHERE o.id=claimed.id RETURNING o.id,o.recipient,o.subject,o.body,o.attempts""",
                (self.tenant,)).fetchall()
        for row in rows:
            try:
                self._send(row)
            except (OSError, smtplib.SMTPException, ValueError) as error:
                # Never log addresses, message text or SMTP credentials.
                emit("booking.email.failed", error_type=type(error).__name__, attempts=row["attempts"])
                with self.store.connect() as db:
                    db.execute("""UPDATE booking_email_outbox SET locked_until=NULL,
                        next_attempt_at=now()+make_interval(secs=>LEAST(3600, 30 * power(2, LEAST(attempts, 7))::int))
                        WHERE id=%s AND delivered_at IS NULL""", (row["id"],))
            else:
                with self.store.connect() as db:
                    db.execute("UPDATE booking_email_outbox SET delivered_at=now(),locked_until=NULL WHERE id=%s",
                               (row["id"],))
                emit("booking.email.delivered")
        return len(rows)
