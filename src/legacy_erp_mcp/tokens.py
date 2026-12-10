"""Confirmation tokens: HMAC-signed, short-lived, bound to one exact proposed change.

token = base64url(json{h: binding hash, c: client id, e: expiry}) + "." + base64url(HMAC-SHA256)

The binding hash covers the canonical proposal *and* the idempotency key, so a token cannot
be reused for a different change, a different key, or by a different client.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def canonical_hash(obj: dict) -> str:
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


class TokenError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class ConfirmationTokens:
    def __init__(self, key: bytes, ttl_s: int = 600, clock=time.time):
        if len(key) < 16:
            raise ValueError("signing key too short")
        self.key = key
        self.ttl_s = ttl_s
        self.clock = clock

    def issue(self, binding_hash: str, client_id: str) -> tuple[str, float]:
        exp = round(self.clock() + self.ttl_s, 3)
        body = _b64(json.dumps({"h": binding_hash, "c": client_id, "e": exp}, separators=(",", ":")).encode())
        sig = _b64(hmac.new(self.key, body.encode(), hashlib.sha256).digest())
        return f"{body}.{sig}", exp

    def verify(self, token: str, binding_hash: str, client_id: str) -> None:
        try:
            body, sig = token.split(".", 1)
            want = _b64(hmac.new(self.key, body.encode(), hashlib.sha256).digest())
            if not hmac.compare_digest(sig, want):
                raise TokenError("CONFIRMATION_INVALID", "confirmation token signature is not valid")
            claims = json.loads(_unb64(body))
        except TokenError:
            raise
        except Exception as e:
            raise TokenError("CONFIRMATION_INVALID", "confirmation token is malformed") from e
        if claims.get("c") != client_id:
            raise TokenError("CONFIRMATION_INVALID", "confirmation token was issued to a different client")
        if not hmac.compare_digest(str(claims.get("h")), binding_hash):
            raise TokenError(
                "CONFIRMATION_MISMATCH",
                "confirmation token does not match this exact change (arguments differ from the dry run, "
                "or the record changed since)",
            )
        if self.clock() > float(claims.get("e", 0)):
            raise TokenError("CONFIRMATION_EXPIRED", "confirmation token has expired")
