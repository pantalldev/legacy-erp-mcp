import asyncio
from pathlib import Path

from mcp import Client

from legacy_erp_mcp.config import ClientIdentity, Settings
from legacy_erp_mcp.server import build_server, build_services


def make_settings(erp, tmp: Path, **kw) -> Settings:
    base = dict(
        erp_url=erp.url,
        drop_dir=erp.drop_dir,
        state_dir=tmp / "mcp",
        signing_key=b"test-signing-key-0123456789abcdef",
        stdio_identity=ClientIdentity("agent", frozenset({"read", "write"})),
        erp_timeout_s=0.5,
        retry_base_delay_s=0.01,
        breaker_reset_s=0.5,
    )
    base.update(kw)
    return Settings(**base)


class Harness:
    """Run tool calls in-process through the real MCP client/server protocol."""

    def __init__(self, settings: Settings):
        self.svc = build_services(settings)
        self.server = build_server(self.svc)
        # one loop for the harness lifetime: the server's HTTP pool is bound to it, as in production
        self.loop = asyncio.new_event_loop()

    def run(self, coro_fn):
        async def go():
            async with Client(self.server) as c:
                return await coro_fn(Caller(c))

        return self.loop.run_until_complete(go())


class Caller:
    def __init__(self, client):
        self.client = client

    async def __call__(self, tool, **args):
        r = await self.client.call_tool(tool, args)
        return r.structured_content
