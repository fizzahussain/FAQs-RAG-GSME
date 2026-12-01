"""Small public UI/API gateway; no database, vector, or provider credentials.

The private application still performs every identity, ownership, review, and
source-access check. This process forwards only the browser's necessary headers
and never accepts a caller-supplied backend address or gateway credential.
"""

from contextlib import asynccontextmanager
import os
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import httpx
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware


REQUEST_HEADERS = {"accept", "authorization", "content-type", "cookie", "if-match",
                   "if-none-match", "if-modified-since", "last-event-id", "origin", "range",
                   "x-gsme-session"}
RESPONSE_HEADERS = {"accept-ranges", "cache-control", "content-disposition", "content-encoding",
                    "content-range", "content-security-policy", "content-type", "etag", "expires",
                    "last-modified", "location", "referrer-policy", "retry-after",
                    "strict-transport-security", "www-authenticate", "x-accel-buffering",
                    "x-content-type-options", "x-gsme-request-id"}


def create_gateway_app(hostport=None, secret=None, origin=None, *, transport=None):
    hostport = hostport or os.getenv("GSME_PRIVATE_BACKEND_HOSTPORT", "")
    secret = secret or os.getenv("GSME_PRIVATE_GATEWAY_SECRET", "")
    origin = (origin or os.getenv("GSME_HOSTED_ORIGIN", "")).rstrip("/")
    backend = urlsplit("http://" + hostport)
    public = urlsplit(origin)
    if (not hostport or not backend.hostname or not backend.port or backend.username
            or backend.password or backend.path or backend.query or backend.fragment
            or backend.netloc != hostport or not 1 <= backend.port <= 65535
            or (backend.hostname not in {"localhost", "127.0.0.1"} and "." in backend.hostname)):
        raise ValueError("Set GSME_PRIVATE_BACKEND_HOSTPORT to the private service host:port")
    if (not public.hostname or public.path or public.query or public.fragment
            or public.username or public.password or public.scheme not in {"http", "https"}
            or (public.scheme != "https" and public.hostname not in {"127.0.0.1", "localhost", "testserver"})):
        raise ValueError("Set GSME_HOSTED_ORIGIN to the exact HTTPS public URL")
    if len(secret) < 32:
        raise ValueError("Public gateway requires a 32-character private gateway secret")

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(120, connect=5),
                                     follow_redirects=False, trust_env=False) as client:
            app.state.client = client
            yield

    app = FastAPI(title="GSME Muse public gateway", docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[public.hostname])
    web = Path(__file__).with_name("web")
    app.mount("/assets", StaticFiles(directory=web), name="assets")

    @app.middleware("http")
    async def browser_boundary(request: Request, call_next):
        if (request.method not in {"GET", "HEAD"} and request.headers.get("origin")
                and request.headers["origin"] != origin):
            return JSONResponse({"detail": "Cross-origin request denied"}, status_code=403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
        if request.url.path == "/" or request.url.path.startswith("/assets/"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self' https://accounts.google.com/gsi/client; "
                "connect-src 'self' https://accounts.google.com; "
                "frame-src 'self' blob: https://accounts.google.com; "
                "style-src 'self' https://accounts.google.com/gsi/style; "
                "img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; "
                "frame-ancestors 'none'; form-action 'self'")
        if origin.startswith("https:"):
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    @app.get("/")
    async def home():
        return FileResponse(web / "index.html")

    @app.get("/health/live")
    async def live():
        return {"status": "alive", "component": "public_gateway"}

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def proxy(path: str, request: Request):
        # The collector endpoint is private-service-only. A public caller must
        # not be able to submit source evidence, even with a stolen source key.
        allowed = (path.startswith(("api/", "operator/")) or path in
                   {"api", "operator", "health/ready", "docs", "redoc", "openapi.json"})
        if not allowed or any(part in {".", ".."} for part in path.split("/")) or "\\" in path:
            raise HTTPException(404, "Not found")
        headers = {key: value for key, value in request.headers.items() if key.lower() in REQUEST_HEADERS}
        headers["x-gsme-private-gateway"] = secret
        target = "http://" + hostport + "/" + path
        if request.url.query:
            target += "?" + request.url.query
        try:
            upstream_request = request.app.state.client.build_request(
                request.method, target, headers=headers,
                content=request.stream() if request.method not in {"GET", "HEAD"} else None)
            upstream = await request.app.state.client.send(upstream_request, stream=True)
        except httpx.RequestError:
            return JSONResponse({"detail": "Application backend is temporarily unavailable"}, status_code=503)
        response_headers = {key: value for key, value in upstream.headers.items()
                            if key.lower() in RESPONSE_HEADERS and key.lower() != "location"}
        location = upstream.headers.get("location")
        if location:
            internal_origin = "http://" + hostport
            response_headers["location"] = (origin + location[len(internal_origin):]
                                            if location.startswith(internal_origin + "/") else location)
        result = StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code,
                                   headers=response_headers, background=BackgroundTask(upstream.aclose))
        for cookie in upstream.headers.get_list("set-cookie"):
            result.raw_headers.append((b"set-cookie", cookie.encode("latin-1")))
        return result

    return app


def main():
    import uvicorn

    uvicorn.run("gsme_rag.hosted.gateway:create_gateway_app", factory=True, host="0.0.0.0",
                port=int(os.getenv("PORT", "10000")), workers=1, proxy_headers=True,
                forwarded_allow_ips=os.getenv("GSME_TRUSTED_PROXY_IPS", "127.0.0.1"))


if __name__ == "__main__":
    main()
