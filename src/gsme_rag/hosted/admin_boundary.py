"""A separately deployed admin UI may use only its configured public origin."""

import hmac
import os
from urllib.parse import urlsplit


def admin_origin():
    origin = os.getenv("GSME_ADMIN_ORIGIN", "").rstrip("/")
    parsed = urlsplit(origin)
    if origin and (parsed.scheme != "https" or not parsed.hostname or parsed.path
                   or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("GSME_ADMIN_ORIGIN must be an exact HTTPS origin")
    return origin


def trusted_admin_origin(request):
    expected = os.getenv("GSME_ADMIN_GATEWAY_SECRET", "")
    supplied = request.headers.get("x-gsme-admin-gateway", "")
    origin = admin_origin()
    if (origin and len(expected) >= 32 and hmac.compare_digest(expected.encode(), supplied.encode())
            and request.headers.get("x-gsme-admin-origin") == origin):
        return origin
    return None
