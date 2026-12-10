"""Settings, read from environment variables (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True)
class ClientIdentity:
    client_id: str
    scopes: frozenset[str]

    def can(self, scope: str) -> bool:
        return scope in self.scopes


def parse_scopes(raw: str) -> frozenset[str]:
    scopes = frozenset(s.strip() for s in raw.replace("+", ",").split(",") if s.strip())
    unknown = scopes - {"read", "write"}
    if unknown:
        raise ValueError(f"unknown scopes: {sorted(unknown)}")
    return scopes


def parse_tokens(raw: str) -> dict[str, ClientIdentity]:
    """'client:read+write:token,other:read:token2' -> {token: identity}."""
    out: dict[str, ClientIdentity] = {}
    for entry in filter(None, (e.strip() for e in raw.split(","))):
        parts = entry.split(":", 2)
        if len(parts) != 3 or not all(parts):
            raise ValueError("MCP_AUTH_TOKENS entries must look like client_id:scopes:token")
        client, scopes, token = parts
        if token == "CHANGE_ME" or len(token) < 24:
            raise ValueError(f"token for {client} is a placeholder or too short (min 24 chars)")
        out[token] = ClientIdentity(client, parse_scopes(scopes))
    return out


@dataclass(frozen=True)
class Settings:
    erp_url: str = "http://127.0.0.1:8070"
    drop_dir: Path = Path("var/drop")
    state_dir: Path = Path("var/mcp")
    auth_tokens: dict[str, ClientIdentity] = field(default_factory=dict)
    stdio_identity: ClientIdentity = ClientIdentity("local-stdio", frozenset({"read"}))
    signing_key: bytes = b""
    approval_threshold: Decimal = Decimal("5000")
    rate_limit_per_min: int = 120
    erp_timeout_s: float = 5.0
    retry_attempts: int = 3
    retry_base_delay_s: float = 0.2
    breaker_failures: int = 3
    breaker_reset_s: float = 15.0
    token_ttl_s: int = 600
    log_level: str = "WARNING"
    write_settle_s: float = 10.0

    @property
    def ws_url(self) -> str:
        return self.erp_url.rstrip("/") + "/erp/ws"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        e = dict(os.environ if env is None else env)
        key = e.get("MCP_SIGNING_KEY", "")
        if not key or key == "CHANGE_ME":
            # No key configured: make a random one for this process. Tokens then die with the
            # process, which is the safe failure mode.
            key = os.urandom(32).hex()
        return cls(
            erp_url=e.get("ERP_URL", cls.erp_url),
            drop_dir=Path(e.get("ERP_DROP_DIR", "var/drop")),
            state_dir=Path(e.get("MCP_STATE_DIR", "var/mcp")),
            auth_tokens=parse_tokens(e.get("MCP_AUTH_TOKENS", "")),
            stdio_identity=ClientIdentity(
                e.get("MCP_STDIO_CLIENT", "local-stdio"), parse_scopes(e.get("MCP_STDIO_SCOPES", "read"))
            ),
            signing_key=key.encode(),
            approval_threshold=Decimal(e.get("MCP_APPROVAL_THRESHOLD", "5000")),
            rate_limit_per_min=int(e.get("MCP_RATE_LIMIT_PER_MIN", "120")),
            erp_timeout_s=float(e.get("MCP_ERP_TIMEOUT_S", "5")),
            retry_attempts=int(e.get("MCP_RETRY_ATTEMPTS", "3")),
            retry_base_delay_s=float(e.get("MCP_RETRY_BASE_DELAY_S", "0.2")),
            breaker_failures=int(e.get("MCP_BREAKER_FAILURES", "3")),
            breaker_reset_s=float(e.get("MCP_BREAKER_RESET_S", "15")),
            token_ttl_s=int(e.get("MCP_TOKEN_TTL_S", "600")),
            log_level=e.get("MCP_LOG_LEVEL", "WARNING").upper(),
            write_settle_s=float(e.get("MCP_WRITE_SETTLE_S", "10")),
        )
