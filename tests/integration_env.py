"""Opt-in guards for tests that write to real PostgreSQL or Qdrant services."""

from urllib.parse import urlsplit


def isolated_postgres(url: str) -> bool:
    """A marker in a query string must never authorize database-writing tests."""
    try:
        parsed = urlsplit(url)
        name = parsed.path.removeprefix("/")
        return (parsed.scheme in {"postgres", "postgresql"}
                and bool(parsed.hostname)
                and name.startswith("gsme_rag_test")
                and "/" not in name
                and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


def local_test_qdrant(url: str) -> bool:
    """Integration tests may create and delete collections only on loopback."""
    try:
        parsed = urlsplit(url)
        return (parsed.scheme in {"http", "https"}
                and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
                and parsed.port is not None
                and not parsed.username and not parsed.password
                and parsed.path in {"", "/"}
                and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


def isolated_services(database_url: str, qdrant_url: str) -> bool:
    return isolated_postgres(database_url) and local_test_qdrant(qdrant_url)
