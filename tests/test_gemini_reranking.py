"""Hosted fallback protocol checks with mocked HTTP, never company content."""

import json
import os
from unittest import TestCase
from unittest.mock import patch

import httpx

from gsme_rag.retrieval.gemini_fallback import GeminiReranker
from gsme_rag.storage.providers import ProviderOperationError


class GeminiRerankingTests(TestCase):
    def setUp(self):
        from gsme_rag.retrieval.gemini_fallback import _outages
        _outages.clear()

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
            self.assertEqual(sent["generationConfig"]["maxOutputTokens"],8192)
            self.assertIn("Full passage A", sent["contents"][0]["parts"][0]["text"])
            for invalid in ([{"index": 0, "score": .8}, {"index": 0, "score": .2}],
                            [{"index": 0, "score": 2}], []):
                client.post.return_value = response(invalid)
                with self.assertRaises(ProviderOperationError):
                    ranker.rank("Question", ["Full passage A", "Full passage B"])
            client.post.return_value = response([], "MAX_TOKENS")
            with self.assertRaises(ProviderOperationError):
                ranker.rank("Question", ["Full passage A"])

    def test_safe_http_and_incomplete_output_diagnostics(self):
        env={"GEMINI_API_KEY":"test-only","GSME_GEMINI_MODEL":"gemini-3.8-flash",
             "GSME_GEMINI_CONTENT_APPROVED":"yes","GSME_EXTERNAL_CONTENT_APPROVED":"yes",
             "GSME_RERANK_CONTENT_APPROVED":"yes"}
        with patch.dict(os.environ,env,clear=True),patch("gsme_rag.retrieval.gemini_fallback.httpx.Client") as factory:
            client=factory.return_value.__enter__.return_value
            ranker=GeminiReranker()
            for status,code in ((400,"gemini_request_invalid"),(403,"gemini_credentials"),(404,"gemini_model_unavailable"),(429,"gemini_rate_limit"),(503,"gemini_provider_unavailable")):
                from gsme_rag.retrieval.gemini_fallback import _outages
                _outages.clear()
                client.post.return_value=httpx.Response(status,request=httpx.Request("POST","https://example.test"),json={"error":"private provider body"})
                with self.assertRaises(ProviderOperationError) as raised:
                    ranker.rank("Question",["Passage"])
                self.assertEqual(raised.exception.error_code,code)
                self.assertNotIn("private",str(raised.exception))
            _outages.clear()
            client.post.return_value=httpx.Response(200,request=httpx.Request("POST","https://example.test"),json={"candidates":[{"finishReason":"MAX_TOKENS"}]})
            with self.assertRaises(ProviderOperationError) as raised:
                ranker.rank("Question",["Passage"])
            self.assertEqual(raised.exception.error_code,"gemini_output_incomplete")
            config=client.post.call_args.kwargs["json"]["generationConfig"]
            self.assertEqual(config["thinkingConfig"],{"thinkingLevel":"low"})

    def test_provider_failure_opens_short_circuit_without_repeated_calls(self):
        env={"GEMINI_API_KEY":"test-only","GSME_GEMINI_MODEL":"gemini-3.8-flash",
             "GSME_GEMINI_CONTENT_APPROVED":"yes","GSME_EXTERNAL_CONTENT_APPROVED":"yes",
             "GSME_RERANK_CONTENT_APPROVED":"yes"}
        with patch.dict(os.environ,env,clear=True),patch("gsme_rag.retrieval.gemini_fallback.httpx.Client") as factory:
            client=factory.return_value.__enter__.return_value
            client.post.side_effect=httpx.ReadTimeout("private socket details")
            ranker=GeminiReranker()
            for expected in ("gemini_timeout","gemini_cooldown"):
                with self.assertRaises(ProviderOperationError) as raised:ranker.rank("Question",["Passage"])
                self.assertEqual(raised.exception.error_code,expected)
            self.assertEqual(client.post.call_count,1)

    def test_google_requires_separate_content_approval(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-only", "GSME_GEMINI_MODEL": "gemini-test"}, clear=True):
            with self.assertRaises(ValueError):
                GeminiReranker()
