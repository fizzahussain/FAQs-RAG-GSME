"""Hosted fallback protocol checks with mocked HTTP, never company content."""

import json
import os
from unittest import TestCase
from unittest.mock import patch

import httpx

from gsme_rag.retrieval.gemini_fallback import GeminiReranker
from gsme_rag.storage.providers import ProviderOperationError


class GeminiRerankingTests(TestCase):
    def test_whole_passages_and_candidate_identity_validation(self):
        env = {"GEMINI_API_KEY": "test-only", "GSME_GEMINI_MODEL": "gemini-test",
               "GSME_GEMINI_CONTENT_APPROVED": "yes", "GSME_EXTERNAL_CONTENT_APPROVED": "yes",
               "GSME_RERANK_CONTENT_APPROVED": "yes"}
        with patch.dict(os.environ, env, clear=True), patch("gsme_rag.retrieval.gemini_fallback.httpx.Client") as factory:
            client = factory.return_value.__enter__.return_value
            def response(scores, finish="STOP"):
                return httpx.Response(200, request=httpx.Request("POST", "https://example.test"), json={
                    "candidates": [{"finishReason": finish, "content": {"parts": [
                        {"text": json.dumps({"scores": scores})}]}}]})
            client.post.return_value = response([{"index": 0, "score": .8}, {"index": 1, "score": .2}])
            ranker = GeminiReranker()
            self.assertEqual([r.index for r in ranker.rank("Question", ["Full passage A", "Full passage B"])], [0, 1])
            sent = client.post.call_args.kwargs["json"]
            self.assertIn("Full passage A", sent["contents"][0]["parts"][0]["text"])
            for invalid in ([{"index": 0, "score": .8}, {"index": 0, "score": .2}],
                            [{"index": 0, "score": 2}], []):
                client.post.return_value = response(invalid)
                with self.assertRaises(ProviderOperationError):
                    ranker.rank("Question", ["Full passage A", "Full passage B"])
            client.post.return_value = response([], "MAX_TOKENS")
            with self.assertRaises(ProviderOperationError):
                ranker.rank("Question", ["Full passage A"])

    def test_google_requires_separate_content_approval(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-only", "GSME_GEMINI_MODEL": "gemini-test"}, clear=True):
            with self.assertRaises(ValueError):
                GeminiReranker()
