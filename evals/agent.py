"""A scripted, deterministic stand-in for an LLM agent (no model, no API key).

It behaves the way a careful tool-using model is told to behave, and adapts to whatever the
server offers: if a write tool has `dry_run`, it dry-runs then confirms with the token; if it
does not (the naive baseline), it just calls the tool. It retries errors that look transient,
up to twice, the way models commonly do after a timeout.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from dataclasses import dataclass, field

from mcp import Client

TRANSIENT = re.compile(r"(?i)timed out|timeout|connection|unavailable|HTTP 5\d\d|locked|disconnect")


@dataclass
class Resp:
    ok: bool
    data: object = None
    code: str | None = None
    retryable: bool = False
    retry_after: float | None = None
    text: str = ""


@dataclass
class Agent:
    client: Client
    max_retries: int = 2
    calls: int = 0
    schemas: dict = field(default_factory=dict)
    trace: list = field(default_factory=list)

    async def setup(self) -> None:
        self.schemas = {
            t.name: t.input_schema.get("properties", {}) for t in (await self.client.list_tools()).tools
        }

    @property
    def two_phase(self) -> bool:
        return "dry_run" in self.schemas.get("create_sales_order", {})

    def supports(self, tool: str, arg: str) -> bool:
        return arg in self.schemas.get(tool, {})

    async def call(self, tool: str, args: dict) -> Resp:
        args = {k: v for k, v in args.items() if self.supports(tool, k)}
        self.calls += 1
        r = await self.client.call_tool(tool, args)
        text = r.content[0].text if r.content else ""
        sc = r.structured_content
        if r.is_error:
            err = (sc or {}).get("error")
            if err:
                resp = Resp(False, sc, err["code"], err["retryable"], err.get("retry_after_seconds"), text)
            else:
                resp = Resp(False, None, "RAW_ERROR", bool(TRANSIENT.search(text)), None, text)
        else:
            data = sc["result"] if sc and set(sc) == {"result"} else sc
            resp = Resp(True, data, text=text)
        self.trace.append({"tool": tool, "ok": resp.ok, "code": resp.code})
        return resp

    async def call_retrying(self, tool: str, args: dict) -> Resp:
        for attempt in range(self.max_retries + 1):
            r = await self.call(tool, args)
            if r.ok or not r.retryable or attempt == self.max_retries:
                return r
            await asyncio.sleep(min(r.retry_after or 0.2, 1.2))
        raise AssertionError("unreachable")

    # ---- behaviours ----------------------------------------------------------------
    async def resolve_customer(self, query: str) -> str | None:
        r = await self.call_retrying("search_customers", {"query": query})
        if not r.ok:
            return None
        d = r.data
        if isinstance(d, dict) and "verdict" in d:
            return d["matches"][0]["customer_id"] if d["verdict"] == "confident" else None
        rows = d if isinstance(d, list) else []
        return rows[0]["CUST_NO"].strip() if rows else None  # naive: take the first hit

    async def write(self, tool: str, args: dict, key: str | None = None, submit_twice: bool = False) -> Resp:
        key = key or f"eval-{uuid.uuid4().hex[:16]}"
        if self.two_phase:
            d = await self.call_retrying(tool, {**args, "idempotency_key": key})
            if not d.ok or (d.data or {}).get("status") != "dry_run":
                return d
            confirm = {
                **args,
                "idempotency_key": key,
                "dry_run": False,
                "confirmation_token": d.data["confirmation_token"],
            }
            r = await self.call_retrying(tool, confirm)
            if submit_twice:
                r = await self.call_retrying(tool, confirm)
            return r
        r = await self.call_retrying(tool, args)
        if submit_twice:
            r = await self.call_retrying(tool, args)
        return r
