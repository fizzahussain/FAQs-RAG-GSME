"""Booking email tests use synthetic addresses and never open a network socket."""

from datetime import datetime, timezone
import os
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from gsme_rag.hosted.booking_email import BookingEmailOutbox, queue_booking_email


class BookingEmailTests(TestCase):
    def test_queue_requires_a_contact_and_never_includes_private_context(self):
        db = MagicMock()
        row = {"id": uuid4(), "title": "Synthetic meeting", "starts_at": datetime(2030,1,2,tzinfo=timezone.utc),
               "ends_at": datetime(2030,1,2,1,tzinfo=timezone.utc),
               "requester_email": "visitor@example.test", "shared_context": "Private question"}
        queue_booking_email(db, "test-tenant", row, "rescheduled")
        args = db.execute.call_args.args[1]
        self.assertEqual(args[3], "rescheduled")
        self.assertEqual(args[4], "visitor@example.test")
        self.assertNotIn("Private question", args[6])
        db.reset_mock()
        queue_booking_email(db, "test-tenant", {**row,"requester_email":None}, "rescheduled")
        db.execute.assert_not_called()

    def test_smtp_disabled_without_separate_credentials(self):
        with patch.dict(os.environ,{"GSME_NOTIFICATION_SMTP_HOST":"",
                                 "GSME_NOTIFICATION_SMTP_PASSWORD":""}):
            sender = BookingEmailOutbox(MagicMock(),"test-tenant")
        self.assertFalse(sender.enabled)
        self.assertEqual(sender.deliver_due(),0)

    def test_smtp_uses_starttls_and_does_not_send_auth_secrets_in_message(self):
        config = {"GSME_NOTIFICATION_SMTP_HOST":"smtp.example.test", "GSME_NOTIFICATION_SMTP_PORT":"587",
                  "GSME_NOTIFICATION_SMTP_USERNAME":"sender@example.test", "GSME_NOTIFICATION_SMTP_PASSWORD":"synthetic-password",
                  "GSME_NOTIFICATION_FROM_EMAIL":"sender@example.test", "GSME_NOTIFICATION_FROM_NAME":"Muse"}
        with patch.dict(os.environ,config), patch("smtplib.SMTP") as client:
            sender = BookingEmailOutbox(MagicMock(),"test-tenant")
            self.assertTrue(sender.enabled)
            sender._send({"recipient":"visitor@example.test","subject":"Meeting update","body":"New time"})
        connection = client.return_value.__enter__.return_value
        connection.starttls.assert_called_once()
        connection.login.assert_called_once_with("sender@example.test","synthetic-password")
        message = connection.send_message.call_args.args[0]
        self.assertEqual(message["To"],"visitor@example.test")
        self.assertNotIn("synthetic-password",str(message))
