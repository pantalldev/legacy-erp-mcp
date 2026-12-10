"""Bearer-token check for the streamable HTTP transport (ASGI middleware).

Requests without a valid token get a 401 before they reach the MCP layer. Tools check the
token again to learn the client's identity and scopes (defence in depth).
"""

from __future__ import annotations

import hmac
import json

from .config import ClientIdentity


def lookup(tokens: dict[str, ClientIdentity], presented: str) -> ClientIdentity | None:
    # constant-time compare against every configured token
    found = None
    for tok, who in tokens.items():
        if hmac.compare_digest(tok.encode(), presented.encode()):
            found = who
    return found


class BearerAuthMiddleware:
    def __init__(self, app, tokens: dict[str, ClientIdentity], exempt_paths: tuple[str, ...] = ("/healthz",)):
        self.app = app
        self.tokens = tokens
        self.exempt = exempt_paths

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("path") in self.exempt:
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        scheme, _, token = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not token or lookup(self.tokens, token.strip()) is None:
            body = json.dumps(
                {"error": "unauthorized", "hint": "send Authorization: Bearer <token>"}
            ).encode()
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"application/json"), (b"www-authenticate", b"Bearer")],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        return await self.app(scope, receive, send)
