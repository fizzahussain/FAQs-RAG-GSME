"""Service-writing tests must never run against an ordinary app database."""

from unittest import TestCase

from tests.integration_env import (
    isolated_postgres,
    isolated_services,
    local_test_qdrant,
)


class IntegrationEnvironmentTests(TestCase):
    def test_database_name_is_checked_from_url_path_only(self):
        self.assertTrue(isolated_postgres(
            "postgresql://tester:secret@127.0.0.1:5432/gsme_rag_test_ci"))
        misleading_query = (
            "postgresql://tester:secret@127.0.0.1:5432/gsme_rag"
            "?application_name=/gsme_rag_test_ci"
        )
        for url in (
            misleading_query,
            "postgresql://tester@127.0.0.1:5432/gsme_rag",
            "http://127.0.0.1/gsme_rag_test_ci",
            "postgresql:///gsme_rag_test_ci",
            "postgresql://tester@127.0.0.1:5432/gsme_rag_test_ci/other",
            "postgresql://tester@127.0.0.1:5432/gsme_rag_test_ci?dbname=gsme_rag",
            "",
        ):
            with self.subTest(url=url):
                self.assertFalse(isolated_postgres(url))

    def test_qdrant_must_be_an_explicit_loopback_endpoint(self):
        for host in ("127.0.0.1", "localhost", "[::1]"):
            self.assertTrue(local_test_qdrant(f"http://{host}:6333"))
        for url in (
            "https://qdrant.example.com:6333",
            "http://127.0.0.1",
            "http://user:password@127.0.0.1:6333",
            "http://127.0.0.1:6333/production",
            "http://127.0.0.1:6333?url=https://qdrant.example.com",
            "http://127.0.0.1:not-a-port",
            "",
        ):
            with self.subTest(url=url):
                self.assertFalse(local_test_qdrant(url))

    def test_both_services_are_required(self):
        db = "postgresql://tester@127.0.0.1/gsme_rag_test_ci"
        self.assertTrue(isolated_services(db, "http://127.0.0.1:6333"))
        self.assertFalse(isolated_services(db, "https://qdrant.example.com:6333"))
        self.assertFalse(isolated_services("postgresql://tester@127.0.0.1/gsme_rag",
                                           "http://127.0.0.1:6333"))
