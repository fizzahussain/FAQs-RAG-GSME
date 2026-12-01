"""Require the public gateway's secret on private application routes."""

import hmac

from fastapi import Request
from fastapi.responses import JSONResponse


def install_private_boundary(app, secret: str) -> None:
    if len(secret) < 32:
        raise ValueError("Private backend requires a 32-character gateway secret")

    @app.middleware("http")
    async def require_gateway(request: Request, call_next):
        # Render health checks and the separately signed website collector do
        # not pass through the public gateway. Neither route exposes documents.
        if request.url.path not in {"/health/live", "/health/ready", "/internal/muse/schedules"}:
            supplied = request.headers.get("x-gsme-private-gateway", "")
            if not hmac.compare_digest(supplied, secret):
                return JSONResponse({"detail": "Private backend"}, status_code=403)
        return await call_next(request)
