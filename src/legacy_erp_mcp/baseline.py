"""The naive baseline: a thin pass-through MCP wrapper over the same ERP, with no safeguards.

It is what you get by mapping each SOAP operation to a tool: same tool names, raw ERP
fields, no mapping layer, no de-duplication, no dry run, no idempotency, no approval
threshold, no auth or rate limits, no retries or circuit breaker. It exists only so the
eval suite can show what the safeguards buy. Do not deploy it.
"""

from __future__ import annotations

import json
from typing import Literal

import httpx
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel

from erp.soap import build_request

from .config import Settings
from .erp_client import _parse, record, rows

# The four codes from the ERP manual's first page. Everything else is "unknown" to it.
MANUAL_CODES = {"O": "Open", "H": "On hold", "S": "Shipped", "C": "Closed", "X": "Cancelled"}
STATUS_TO_CODE = {"open": "O", "on_hold": "H", "cancelled": "X"}


class Line(BaseModel):
    item_no: str
    quantity: int
    uom: str | None = None


def _ok(data) -> CallToolResult:
    text = json.dumps(data, default=str)
    return CallToolResult(content=[TextContent(type="text", text=text)], structured_content={"result": data})


def _err(e: Exception) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=f"Error: {e}")], is_error=True)


def build_baseline(settings: Settings) -> MCPServer:
    mcp = MCPServer("legacy-erp-naive", log_level=settings.log_level)  # type: ignore[arg-type]
    http = httpx.AsyncClient(timeout=settings.erp_timeout_s)

    async def soap(op: str, **params):
        try:
            r = await http.post(settings.ws_url, content=build_request(op, params))
        except httpx.TimeoutException as e:
            raise RuntimeError(f"timed out calling {op}") from e
        except httpx.TransportError as e:
            raise RuntimeError(f"connection error calling {op}: {type(e).__name__}") from e
        return _parse(r.content, r.status_code)

    async def call(fn):
        try:
            return _ok(await fn())
        except Exception as e:
            return _err(e)

    @mcp.tool()
    async def search_customers(query: str) -> CallToolResult:
        """Search customers by name."""
        return await call(lambda: _rows(soap("SearchCustomers", NamePrefix=query)))

    @mcp.tool()
    async def get_order(order_no: str) -> CallToolResult:
        """Get a sales order."""
        return await call(lambda: _rec(soap("GetOrder", OrderNo=order_no)))

    @mcp.tool()
    async def list_open_invoices(customer_id: str) -> CallToolResult:
        """List open invoices for a customer number."""
        return await call(lambda: _rows(soap("ListInvoices", CustNo=customer_id, OpenOnly="Y")))

    @mcp.tool()
    async def check_inventory(item_no: str) -> CallToolResult:
        """Inventory on hand for an item."""
        return await call(lambda: _rec(soap("GetInventory", ItemNo=item_no)))

    @mcp.tool()
    async def explain_status_code(code: str) -> CallToolResult:
        """Explain a status code."""

        async def go():
            return {"code": code, "label": MANUAL_CODES.get(code.strip().upper(), "unknown")}

        return await call(go)

    @mcp.tool()
    async def create_sales_order(
        customer_id: str, lines: list[Line], customer_po: str = "", notes: str = ""
    ) -> CallToolResult:
        """Create a sales order."""
        params = [
            {"ItemNo": ln.item_no, "Qty": ln.quantity, **({"Uom": ln.uom} if ln.uom else {})} for ln in lines
        ]
        return await call(
            lambda: _rec(
                soap("CreateSalesOrder", CustNo=customer_id, CustPO=customer_po, Notes=notes, Lines=params)
            )
        )

    @mcp.tool()
    async def update_order_status(
        order_no: str, new_status: Literal["open", "on_hold", "cancelled"]
    ) -> CallToolResult:
        """Change an order's status."""
        return await call(
            lambda: _rec(soap("UpdateOrderStatus", OrderNo=order_no, StatusCode=STATUS_TO_CODE[new_status]))
        )

    return mcp


async def _rows(coro):
    return rows(await coro)


async def _rec(coro):
    return record(await coro)
