"""Sharing meeting context and global cache never widens document access."""

from contextlib import contextmanager
from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import Mock
from uuid import uuid4

from fastapi import HTTPException

from gsme_rag.hosted.access import Principal
from gsme_rag.hosted.bookings import BookingService
from gsme_rag.hosted.public_cache import PublicAnswerCache, all_public_faq_sources


class FakeStore:
    def __init__(self, execute):
        self.execute = execute

    @contextmanager
    def connect(self):
        yield self


class ContextAndCacheTests(TestCase):
    def test_meeting_context_requires_consent_and_owned_chat(self):
        subject = "supabase:" + str(uuid4())
        principal = Principal(subject)
        chat_id = uuid4()
        body = Mock(share_prior_context=False, context_chat_id=chat_id)
        service = BookingService(FakeStore(lambda *_: None), "company", Mock())
        with self.assertRaises(HTTPException) as denied:
            service._shared_context(None, principal, body)
        self.assertEqual(denied.exception.status_code, 422)

        def execute(sql, values=()):
            if "FROM hosted_chats" in sql:
                self.assertEqual(values, (chat_id, "company", subject))
                return Mock(fetchone=lambda: None)
            raise AssertionError(sql)

        body.share_prior_context = True
        service.store = FakeStore(execute)
        with self.assertRaises(HTTPException) as missing:
            service._shared_context(service.store, principal, body)
        self.assertEqual(missing.exception.status_code, 404)

    def test_meeting_context_contains_only_questions_and_own_prior_requests(self):
        subject = "supabase:" + str(uuid4())
        chat_id = uuid4()
        def execute(sql, values=()):
            if "FROM hosted_chats" in sql:
                return Mock(fetchone=lambda: {"id": chat_id})
            if "FROM hosted_chat_turns" in sql:
                return Mock(fetchall=lambda: [{"question": "What is a tapeout?"}])
            if "FROM calendar_bookings" in sql:
                self.assertEqual(values, ("company", subject))
                return Mock(fetchall=lambda: [{"title": "Earlier planning meeting",
                    "request_note": "Discuss dates", "state": "confirmed",
                    "starts_at": datetime(2026, 12, 8, tzinfo=timezone.utc)}])
            raise AssertionError(sql)

        store = FakeStore(execute)
        service = BookingService(store, "company", Mock())
        body = Mock(share_prior_context=True, context_chat_id=chat_id)
        result = service._shared_context(store, Principal(subject), body)
        self.assertIn("Question: What is a tapeout?", result)
        self.assertIn("Earlier planning meeting", result)
        self.assertIn("confirmed, 2026-12-08", result)
        self.assertNotIn("answer", result.casefold())

    def test_public_cache_rejects_mixed_private_sources(self):
        public, private = uuid4(), uuid4()
        report = {"results": [{"context_parts": [
            {"version_id": str(public), "chunk_id": "public"},
            {"version_id": str(private), "chunk_id": "private"}]}]}
        def execute(sql, values=()):
            self.assertIn("a.visibility='company_faq'", sql)
            self.assertEqual(values[2:], ("company", "company"))
            return Mock(fetchall=lambda: [{"version_id": public, "source_chunk_id": "public"}])
        self.assertFalse(all_public_faq_sources(FakeStore(execute), "company", report))

    def test_public_cache_accepts_only_current_published_faq(self):
        public = uuid4()
        report = {"results": [{"context_parts": [
            {"version_id": str(public), "chunk_id": "public"}]}]}
        store = FakeStore(lambda *_: Mock(fetchall=lambda: [
            {"version_id": public, "source_chunk_id": "public"}]))
        self.assertTrue(all_public_faq_sources(store, "company", report))

    def test_public_cache_reuses_value_across_instances(self):
        stored = {}
        def execute(sql, values=()):
            if sql.startswith("SELECT response"):
                value = stored.get((values[0], values[1]))
                return Mock(fetchone=lambda: {"response": value} if value else None)
            if sql.startswith("INSERT INTO hosted_public_answer_cache"):
                stored[(values[0], values[1])] = values[2].obj
            return Mock()
        store = FakeStore(execute)
        answer = {"status": "answered", "citations": [{"source_id": "E1"}]}
        PublicAnswerCache(store, "company").put("fingerprint", answer)
        self.assertEqual(PublicAnswerCache(store, "company").get("fingerprint"), answer)
        self.assertIsNone(PublicAnswerCache(store, "other-company").get("fingerprint"))
        PublicAnswerCache(store, "company").put("negative", {"status": "insufficient_evidence"})
        self.assertIsNone(PublicAnswerCache(store, "company").get("negative"))
