"""Ordinary text needs no review forms; extraction uncertainty stays out of search."""

import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from docx import Document
from qdrant_client import QdrantClient

from gsme_rag.storage.acceptance import clean_text_eligible, CLEAN_TEXT_POLICY
from gsme_rag.storage.admin import create_admin_app
from gsme_rag.storage.config import Settings
from gsme_rag.storage.postgres import EvidenceStore, _chunk_warning_codes, _page_warning_codes
from tests.integration_env import isolated_services


class AutomaticAcceptanceTests(TestCase):
    def test_embedding_configuration_errors_are_specific_and_never_retryable(self):
        from gsme_rag.storage.providers import CohereEmbeddings, ProviderConfigurationError
        for key, approved, code in [("", "yes", "embedding_key_missing"),
                                    ("synthetic-secret", "no", "embedding_content_not_approved")]:
            with self.subTest(code=code), patch.dict(os.environ, {
                    "COHERE_API_KEY": key, "GSME_EXTERNAL_CONTENT_APPROVED": approved}):
                with self.assertRaises(ProviderConfigurationError) as caught:
                    CohereEmbeddings(1024)
                self.assertEqual(caught.exception.error_code, code)
                self.assertFalse(caught.exception.retryable)
                self.assertNotIn("synthetic-secret", str(caught.exception))

    def test_provider_errors_distinguish_cooldown_from_permanent_failures(self):
        from gsme_rag.storage.providers import CohereEmbeddings
        class Failure(Exception):
            def __init__(self, status, message):
                self.status_code=status; self.body={"message":message}; self.headers={"Retry-After":"75"}
        rate=CohereEmbeddings._failure("token count",Failure(429,"Too many requests per minute"))
        self.assertTrue(rate.retryable)
        self.assertEqual(rate.retry_after_seconds,75)
        self.assertEqual(rate.error_code,"rate_limit")
        for status,message,code in [(429,"Monthly quota exceeded","quota_exhausted"),
                                    (429,"Trial key limit is 1000 API calls / month","quota_exhausted"),
                                    (429,"Trial key limit is 1000 API calls per month","quota_exhausted"),
                                    (401,"Invalid key","credentials"),(403,"Access denied","credentials")]:
            error=CohereEmbeddings._failure("embedding",Failure(status,message))
            self.assertFalse(error.retryable)
            self.assertEqual(error.error_code,code)

    def test_region_warnings_do_not_block_unrelated_clean_prose(self):
        codes = ["ocr_needs_review", "table_needs_review", "visual_evidence_missing",
                 "formula_table_needs_review", "figure_needs_review", "pdf_table_inferred"]
        self.assertEqual(_chunk_warning_codes(codes, "section", False), [])
        self.assertTrue(clean_text_eligible("Selectable source paragraph.", "section", False,
            warning_codes=_chunk_warning_codes(codes, "section", False)))
        self.assertEqual(_chunk_warning_codes(codes, "paragraph", False), [])
        self.assertTrue(clean_text_eligible("Ordinary PDF paragraph.", "paragraph", False,
            warning_codes=_chunk_warning_codes(codes, "paragraph", False)))
        for kind, review in [("section", True), ("paragraph", True), ("table_row", True),
                             ("table_row", False), ("visual_gap", True)]:
            self.assertEqual(_chunk_warning_codes(codes, kind, review), sorted(codes))
        for code in ["text_fidelity_needs_review", "vector_content_needs_review", "link_target_missing", "unknown_warning"]:
            self.assertEqual(_chunk_warning_codes(codes + [code], "section", False), [code])
            self.assertFalse(clean_text_eligible("Paragraph with unresolved diagnostic.", "paragraph", False,
                warning_codes=_chunk_warning_codes(codes + [code], "paragraph", False)))

    def test_only_clean_text_is_automatic(self):
        self.assertTrue(clean_text_eligible("Normal source prose.", "section", False))
        self.assertTrue(clean_text_eligible("A simple selectable-text PDF paragraph.", "paragraph", False))
        self.assertFalse(clean_text_eligible("A simple selectable-text PDF paragraph.", "paragraph", False,
            policy_basis="automatic_clean_text_v1"))
        self.assertFalse(clean_text_eligible("A paragraph with uncertain OCR.", "paragraph", True))
        self.assertFalse(clean_text_eligible("An ordinary paragraph with a damaged glyph \ufffd.", "paragraph", False))
        self.assertFalse(clean_text_eligible(")\n\n)", "section", False))
        self.assertTrue(clean_text_eligible("Find [here](<https://example.invalid/?lot=A17>).", "question_answer", False))
        for text, kind, review, status, warnings in [
            ("OCR LOT A17", "section", True, "pending", []),
            ("inferred cells", "table_row", True, "pending", []),
            ("plain", "section", False, "rejected", []),
            ("plain", "section", False, "excluded", []),
            ("here", "question_answer", False, "pending", ["link_target_missing"]),
            ("DPPM = (", "section", False, "pending", []),
            ("unknown \ue001 glyph", "section", False, "pending", []),
            ("broken \ufffd glyph", "section", False, "pending", []),
            ("(cid:34)", "section", False, "pending", []),
            ("Image text (OCR): A17", "section", False, "pending", []),
            ("Visual evidence on page 101", "section", False, "pending", []),
            ("```code```", "section", False, "pending", []),
            ("chart 20%, 80%", "visual", False, "pending", []),
        ]:
            with self.subTest(text=text):
                self.assertFalse(clean_text_eligible(text, kind, review, status, warnings))


DB = os.getenv("GSME_TEST_DATABASE_URL", "")
QDRANT = os.getenv("GSME_TEST_QDRANT_URL", "")


@skipUnless(isolated_services(DB, QDRANT), "Requires isolated PostgreSQL and local Qdrant")
class AutomaticIngestionIntegrationTests(TestCase):
    @staticmethod
    def _cleanup_vectors(collection):
        client = QdrantClient(url=QDRANT)
        try:
            if client.collection_exists(collection):
                client.delete_collection(collection)
        finally:
            client.close()

    def test_ingest_and_search_without_reviewer_or_notes_then_respect_revocation(self):
        token = "synthetic-automatic-ingest-token-20-characters"
        with TemporaryDirectory() as temporary:
            settings = Settings(DB, QDRANT, Path(temporary) / "data", collection="gsme_auto_" + uuid4().hex[:10], dimension=32)
            self.addCleanup(self._cleanup_vectors, settings.collection + "_synthetic")
            store = EvidenceStore(DB)
            store.migrate()
            # PostgreSQL must enforce the same clean-paragraph policy as Python.
            with store.connect() as db:
                allowed = db.execute("""SELECT evidence_acceptance_allowed(
                    false,'automatic_clean_text_v2',false,%s::jsonb,'paragraph',%s) AS allowed""",
                    (json.dumps(["visual_evidence_missing", "pdf_table_inferred"]),
                     "Ordinary selectable paragraph on a page with an unrelated figure.")).fetchone()["allowed"]
                held = db.execute("""SELECT evidence_acceptance_allowed(
                    false,'automatic_clean_text_v2',true,'[]'::jsonb,'paragraph',%s) AS allowed""",
                    ("OCR reading needs review",)).fetchone()["allowed"]
                legacy_paragraph = db.execute("""SELECT evidence_acceptance_allowed(
                    false,'automatic_clean_text_v1',false,'[]'::jsonb,'paragraph',%s) AS allowed""",
                    ("Legacy policy did not accept paragraph chunks.",)).fetchone()["allowed"]
                self.assertTrue(allowed)
                self.assertFalse(held)
                self.assertFalse(legacy_paragraph)
            source = Path(temporary) / "mixed.docx"
            doc = Document()
            for question, answer in [("Who coordinates the synthetic service?", "Muse coordinates the synthetic service."),
                                     ("Where is the schedule?", "The schedule can be found here."),
                                     ("What is the damaged formula?", "DPPM = (")]:
                doc.add_heading(question, 2)
                doc.add_paragraph(answer)
            doc.save(source)
            tenant = "auto-" + uuid4().hex
            with patch.dict(os.environ, {"GSME_REVIEW_AUTH_TOKEN": token, "GSME_AUTHORIZED_REVIEWERS": ""}):
                with TestClient(create_admin_app(settings, store), base_url="http://127.0.0.1:8010",
                                client=("127.0.0.1", 12345)) as client:
                    headers = {"X-GSME-Token": token}
                    with source.open("rb") as file:
                        submitted = client.post("/api/submit", headers=headers, data={"tenant": tenant},
                                                files={"file": (source.name, file)}).json()
                    # A legacy parser attached an image/table warning to nearby
                    # prose. Preserve raw warnings, but do not trust OCR/formulas.
                    with patch("gsme_rag.storage.postgres._page_warning_codes", side_effect=lambda parsed, chunk:
                               sorted(set(_page_warning_codes(parsed, chunk)) |
                                      {"ocr_needs_review", "visual_evidence_missing", "table_needs_review"})):
                        client.post("/api/ingest", headers=headers, json={"tenant": tenant, "job_id": submitted["job_id"]})
                    body = {"tenant": tenant, "version_id": submitted["version_id"],
                            "document_id": submitted["document_id"], "provider": "fake"}
                    self.assertEqual(client.post("/api/ingest-ready", json=body).status_code, 401)
                    self.assertEqual(client.post("/api/ingest-ready", headers=headers,
                                                 json={**body, "tenant": "foreign"}).status_code, 404)
                    self.assertEqual(client.post("/api/ingest-ready", headers=headers,
                                                 json={**body, "provider": "cohere"}).status_code, 400)
                    response = client.post("/api/ingest-ready", headers=headers, json=body)
                    self.assertEqual(response.status_code, 200, response.text)
                    result = response.json()
                    self.assertEqual((result["state"], result["accepted"], result["held"], result["indexed"]),
                                     ("searchable", 1, 2, 1))
                    repeated = client.post("/api/ingest-ready", headers=headers, json=body).json()
                    self.assertEqual((repeated["newly_accepted"], repeated["indexed"]), (0, 0))
                    inspection = store.inspect_version(tenant, submitted["version_id"])
                    self.assertEqual([c["evidence_status"] for c in inspection["chunks"]], ["approved", "pending", "pending"])
                    clean = inspection["chunks"][0]
                    self.assertIn("visual_evidence_missing", clean["raw_warning_codes"])
                    self.assertFalse(clean["source_verified"])
                    self.assertEqual(clean["approval_basis"], CLEAN_TEXT_POLICY)
                    query = {"tenant": tenant, "provider": "fake", "question": "Who coordinates the synthetic service?"}
                    hits = client.post("/api/retrieve", headers=headers, json=query).json()["results"]
                    self.assertEqual(len(hits), 1)
                    self.assertFalse(hits[0]["source_verified"])
                    self.assertEqual(hits[0]["approval_basis"], CLEAN_TEXT_POLICY)
                    # Ordinary ingestion cannot silently undo a later human rejection.
                    store.record_review(tenant, submitted["version_id"], clean["source_chunk_id"],
                                        "rejected", "test-operator", "Revoked synthetic fixture", False)
                    rejected = client.post("/api/ingest-ready", headers=headers, json=body).json()
                    self.assertEqual((rejected["accepted"], rejected["held"], rejected["excluded"]), (0, 2, 1))
                    self.assertEqual(client.post("/api/retrieve", headers=headers, json=query).json()["results"], [])
                    # Neither missing links nor broken equations may be indexed by forged policy decisions.
                    with store.connect() as db:
                        uncertain = db.execute("SELECT * FROM evidence_chunks WHERE version_id=%s AND evidence_status='pending'",
                                               (submitted["version_id"],)).fetchall()
                        for row in uncertain:
                            self.assertFalse(db.execute("SELECT evidence_acceptance_allowed(false,%s,%s,%s::jsonb,%s,%s) AS allowed",
                                (CLEAN_TEXT_POLICY, row["review_required"], json.dumps(row["warning_codes"]),
                                 row["chunk_type"], row["evidence_text"])).fetchone()["allowed"])
