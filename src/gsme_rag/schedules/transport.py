"""Authenticated transfer of public schedule evidence from the collector."""

import hashlib
import hmac
import time


def signature(secret: str, timestamp: int, body: bytes) -> str:
    if len(secret) < 32:
        raise ValueError("GSME_MUSE_SYNC_SECRET must contain at least 32 characters")
    message = str(timestamp).encode("ascii") + b"\n" + body
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify(secret: str, timestamp: str, supplied: str, body: bytes, *, now=None) -> bool:
    try:
        instant = int(timestamp)
        if abs(int(time.time() if now is None else now) - instant) > 300:
            return False
        expected = signature(secret, instant, body)
        return hmac.compare_digest(expected, supplied)
    except (ValueError, TypeError, UnicodeError):
        return False
