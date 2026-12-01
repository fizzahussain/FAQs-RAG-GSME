"""Public/private split: no caller can select a backend or bypass its gate."""

import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx

from gsme_rag.hosted.gateway import create_gateway_app
from gsme_rag.hosted.private_boundary import install_private_boundary


SECRET = "locally-generated-test-secret-32-characters"


class GatewayTests(unittest.TestCase):
    def app(self, handler):
        return create_gateway_app("private:10000", SECRET, "http://testserver",
                                  transport=httpx.MockTransport(handler))

    def test_public_image_has_no_storage_or_provider_credentials(self):
        from pathlib import Path
        image = (Path(__file__).parents[1] / "Dockerfile.public").read_text(encoding="utf-8")
        self.assertNotIn("storage,hosted", image)
        self.assertNotIn("COHERE_API_KEY", image)
        self.assertNotIn("GSME_DATABASE_URL", image)
        self.assertIn("hosted/gateway.py", image)
        blueprint = (Path(__file__).parents[1] / "render.separated.yaml").read_text(encoding="utf-8")
        public = blueprint.split("name: gsme-muse-public", 1)[1].split("- type: pserv", 1)[0]
        self.assertIn("name: gsme-muse-core", blueprint)
        self.assertNotIn("GSME_DATABASE_URL", public)
        self.assertNotIn("COHERE_API_KEY", public)
        self.assertNotIn("GSME_QDRANT_API_KEY", public)

    def test_forwards_only_needed_headers_body_and_cookie(self):
        seen = {}

        def handler(request):
            seen.update(path=request.url.path, body=request.read(), headers=dict(request.headers))
            return httpx.Response(200, stream=httpx.ByteStream(b'{"ok":true}'),
                                  headers={"set-cookie": "gsme_guest=abc; Path=/; HttpOnly",
                                           "x-gsme-request-id": "abc-123", "content-type": "application/json"})

        with TestClient(self.app(handler)) as client:
            response = client.post("/api/chat?mode=test", json={"question": "hello"},
                                   headers={"Authorization": "Bearer token", "X-GSME-Session": "1",
                                            "X-GSME-Private-Gateway": "attacker", "X-Forwarded-For": "1.2.3.4",
                                            "Origin": "http://testserver"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(seen["path"], "/api/chat")
        self.assertIn(b'"question":"hello"', seen["body"])
        self.assertEqual(seen["headers"]["x-gsme-private-gateway"], SECRET)
        self.assertNotIn("x-forwarded-for", seen["headers"])
        self.assertEqual(response.headers["x-gsme-request-id"], "abc-123")
        self.assertIn("gsme_guest=abc", response.headers["set-cookie"])

    def test_stream_and_redirect_remain_public(self):
        def handler(request):
            if request.url.path == "/api/chat/stream":
                return httpx.Response(200, stream=httpx.ByteStream(b"event: done\ndata: {}\n\n"),
                                      headers={"content-type": "text/event-stream"})
            return httpx.Response(307, stream=httpx.ByteStream(b""),
                                  headers={"location": "http://private:10000/api/chat/"})

        with TestClient(self.app(handler)) as client:
            stream = client.post("/api/chat/stream", content=b"{}", follow_redirects=False)
            redirect = client.get("/api/chat", follow_redirects=False)
        self.assertEqual(stream.status_code, 200)
        self.assertIn("event: done", stream.text)
        self.assertEqual(stream.headers["content-type"], "text/event-stream")
        self.assertEqual(redirect.headers["location"], "http://testserver/api/chat/")

    def test_internal_collector_and_unknown_paths_are_not_proxied(self):
        calls = []

        def handler(request):
            calls.append(request.url.path)
            return httpx.Response(200)

        with TestClient(self.app(handler)) as client:
            self.assertEqual(client.post("/internal/muse/schedules", content=b"{}").status_code, 404)
            self.assertEqual(client.get("/unexpected").status_code, 404)
            self.assertEqual(client.post("/api/chat", content=b"{}",
                                         headers={"Origin": "https://evil.example"}).status_code, 403)
            self.assertEqual(client.get("/health/live").json()["component"], "public_gateway")
        self.assertFalse(calls)

    def test_backend_outage_does_not_leak_internal_address(self):
        def unavailable(request):
            raise httpx.ConnectError("private:10000 unavailable", request=request)

        with TestClient(self.app(unavailable)) as client:
            response = client.get("/api/config")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private:10000", response.text)

    def test_invalid_configuration_fails_closed(self):
        with self.assertRaises(ValueError):
            create_gateway_app("https://evil.example/path", SECRET, "http://testserver")
        with self.assertRaises(ValueError):
            create_gateway_app("evil.example:10000", SECRET, "http://testserver")
        with self.assertRaises(ValueError):
            create_gateway_app("private:10000", "too-short", "http://testserver")


class PrivateBoundaryTests(unittest.TestCase):
    def test_core_requires_gateway_but_allows_health_and_signed_collector_route(self):
        core = FastAPI()

        @core.get("/api/private")
        def private():
            return {"value": "private"}

        @core.post("/internal/muse/schedules")
        def collector():
            return {"collector": True}

        @core.get("/health/ready")
        def health():
            return {"status": "ready"}

        install_private_boundary(core, SECRET)
        with TestClient(core) as client:
            self.assertEqual(client.get("/api/private").status_code, 403)
            self.assertEqual(client.get("/api/private", headers={"X-GSME-Private-Gateway": "wrong"}).status_code, 403)
            self.assertEqual(client.get("/api/private", headers={"X-GSME-Private-Gateway": SECRET}).json(),
                             {"value": "private"})
            self.assertEqual(client.get("/health/ready").status_code, 200)
            self.assertEqual(client.post("/internal/muse/schedules").status_code, 200)

    def test_weak_core_secret_is_rejected(self):
        with self.assertRaises(ValueError):
            install_private_boundary(FastAPI(), "short")


if __name__ == "__main__":
    unittest.main()
