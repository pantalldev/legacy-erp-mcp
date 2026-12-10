"""Print a short demo transcript: a scripted agent talking to the MCP server over stdio.

Starts the fictional ERP in-process, launches the MCP server as a subprocess, and walks
through a lookup, a safe write (dry run, confirm, retry) and a fault. Synthetic data only.
    python scripts/demo.py > docs/demo-transcript.txt
"""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
import tempfile
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from erp.server import start_in_thread  # noqa: E402


def _redact(obj):
    if isinstance(obj, dict):
        return {
            k: (v[:12] + "...(shortened)" if k == "confirmation_token" and v else _redact(v))
            for k, v in obj.items()
        }
    return obj


def show(label: str, obj) -> None:
    text = json.dumps(_redact(obj), indent=2, default=str)
    if len(text) > 1400:
        text = text[:1400] + "\n  ... (truncated)"
    print(f"\n$ {label}\n{text}")


async def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="erp-demo-"))
    erp = start_in_thread(db_path=tmp / "erp.sqlite", drop_dir=tmp / "drop")
    env = {
        "ERP_URL": erp.url,
        "ERP_DROP_DIR": str(erp.drop_dir),
        "MCP_STATE_DIR": str(tmp / "mcp"),
        "MCP_STDIO_SCOPES": "read+write",
        "MCP_SIGNING_KEY": secrets.token_hex(32),
        "MCP_ERP_TIMEOUT_S": "1",
        "MCP_LOG_LEVEL": "ERROR",
        "PYTHONPATH": str(ROOT),
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "legacy_erp_mcp"], env=env, cwd=str(ROOT)
    )
    print("# Demo transcript (fictional ERP, synthetic data, scripted client; no LLM)")
    async with Client(params) as c:

        async def call(tool, **args):
            r = await c.call_tool(tool, args)
            show(f"{tool} {json.dumps(_redact(args))[:200]}", r.structured_content)
            return r.structured_content

        await call("search_customers", query="bright water supply")
        await call("search_customers", query="kestrel")
        await call("list_open_invoices", customer_id="C00012")
        await call("get_order", order_no="so#100031")
        await call("check_inventory", item_no="hw1001", unit="CS12")
        lines = [{"item_no": "TL-6002", "quantity": 24, "uom": "EA"}]
        d = await call(
            "create_sales_order", customer_id="C00023", lines=lines, idempotency_key="demo-order-0001"
        )
        print("\n# The ERP will now commit the order but reply too late (timeout after commit).")
        erp.core.faults.slow_op, erp.core.faults.slow_delay_s, erp.core.faults.slow_count = (
            "CreateSalesOrder",
            2.0,
            1,
        )
        confirm = dict(
            customer_id="C00023",
            lines=lines,
            idempotency_key="demo-order-0001",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )
        await call("create_sales_order", **confirm)
        print("\n# The client retries the same call. No second order is created.")
        await call("create_sales_order", **confirm)
        print(f"\n# Orders created in the ERP during this demo: {erp.core.count_orders() - 40}")
    erp.stop()


if __name__ == "__main__":
    asyncio.run(main())
