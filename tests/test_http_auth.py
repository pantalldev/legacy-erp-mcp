"""The streamable HTTP transport: bearer auth at the edge, identity and scopes per tool call."""

import asyncio
import socket
import threading
import time

import httpx
import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from legacy_erp_mcp.auth import BearerAuthMiddleware
from legacy_erp_mcp.config import parse_tokens
from legacy_erp_mcp.server import build_server, build_services

from .helpers import make_settings

WRITER = "w" * 32
READER = "r" * 32


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def http_server(erp, tmp_path):
    settings = make_settings(
        erp, tmp_path, auth_tokens=parse_tokens(f"writer:read+write:{WRITER},reader:read:{READER}")
    )
    svc = build_services(settings)
    app = BearerAuthMiddleware(build_server(svc).streamable_http_app(), settings.auth_tokens)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp", svc
    server.should_exit = True
    t.join(5)


def test_missing_or_bad_token_gets_401(http_server):
    url, _ = http_server
    assert httpx.post(url, json={}).status_code == 401
    assert httpx.post(url, json={}, headers={"Authorization": "Bearer nope"}).status_code == 401
    assert httpx.post(url, json={}, headers={"Authorization": f"Basic {WRITER}"}).status_code == 401


def _call(url, token, tool, args):
    async def go():
        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"})
        async with Client(streamable_http_client(url, http_client=http)) as c:
            return (await c.call_tool(tool, args)).structured_content

    return asyncio.run(go())


def test_scopes_enforced_per_client(http_server):
    url, svc = http_server
    args = {
        "customer_id": "C00023",
        "lines": [{"item_no": "LB-5001", "quantity": 1}],
        "idempotency_key": "http-0001",
    }
    assert _call(url, READER, "create_sales_order", args)["error"]["code"] == "FORBIDDEN"
    assert _call(url, WRITER, "create_sales_order", args)["status"] == "dry_run"
    assert _call(url, READER, "explain_status_code", {"code": "HLD"})["label"] == "On hold"
    who = [(r["client_id"], r["outcome"]) for r in svc.store.audit_rows()]
    assert who == [("reader", "FORBIDDEN"), ("writer", "dry_run"), ("reader", "ok")]
