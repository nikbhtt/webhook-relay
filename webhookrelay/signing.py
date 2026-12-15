"""HMAC-SHA256 webhook signatures with a timestamp to block replays.

Header format (same idea as the big payment providers use):

    Webhook-Signature: t=1700000000,v1=<hex hmac>[,v1=<hex hmac>...]

The signed message is ``f"{t}.{body}"`` so the timestamp cannot be swapped
without breaking the signature. Several ``v1`` values are allowed so a sender
can sign with an old and a new secret while a key is being rotated.
"""

from __future__ import annotations

import hashlib
import hmac
from typing import Iterable


class SignatureError(Exception):
    """Raised when a signature header is missing, malformed, stale or wrong.

    ``reason`` is a short machine-readable code for logs and metrics. It is
    never sent back to the caller, so an attacker learns nothing from it.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _mac(secret: str, timestamp: int, body: bytes) -> str:
    msg = str(timestamp).encode() + b"." + body
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def sign(secret: str, body: bytes, timestamp: int) -> str:
    """Build the header value a sender would attach to ``body``."""
    return f"t={int(timestamp)},v1={_mac(secret, int(timestamp), body)}"


def parse_header(header: str | None) -> tuple[int, list[str]]:
    if not header:
        raise SignatureError("missing")
    timestamp = None
    sigs: list[str] = []
    for part in header.split(","):
        key, sep, value = part.strip().partition("=")
        if not sep:
            raise SignatureError("malformed")
        if key == "t":
            if not value.isdigit():
                raise SignatureError("malformed")
            timestamp = int(value)
        elif key == "v1":
            if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
                raise SignatureError("malformed")
            sigs.append(value)
        # unknown keys (future schemes) are ignored on purpose
    if timestamp is None or not sigs:
        raise SignatureError("malformed")
    return timestamp, sigs


def verify(header: str | None, body: bytes, secrets: Iterable[str], *,
           now: float, tolerance: int = 300) -> int:
    """Check ``header`` against ``body``. Returns the signed timestamp.

    Raises SignatureError with reason missing / malformed / stale / future /
    mismatch. Every candidate is compared in constant time, and all of them
    are checked even after a match so timing does not reveal which secret won.
    """
    timestamp, sigs = parse_header(header)
    if timestamp < now - tolerance:
        raise SignatureError("stale")
    if timestamp > now + tolerance:
        raise SignatureError("future")
    ok = False
    for secret in secrets:
        expected = _mac(secret, timestamp, body)
        for candidate in sigs:
            ok |= hmac.compare_digest(expected, candidate)
    if not ok:
        raise SignatureError("mismatch")
    return timestamp
