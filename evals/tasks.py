"""The scripted task suite. Every task is synthetic and deterministic.

Each task gets a freshly seeded ERP and a fresh MCP server process. A task returns an
Outcome; the runner adds what it can observe in the ERP itself (orders actually created).
Truth comes from the ERP's seed (`ground_truth`), never from the server under test.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from erp import seed
from erp.core import ErpCore
from legacy_erp_mcp.approvals import ApprovalQueue

from .agent import Agent

# An independent statement of what each status means, written from the seed, for scoring.
STATUS_LABEL = {
    "open": "Open", "on_hold": "On hold", "backordered": "Backordered",
    "shipped": "Shipped", "closed": "Closed", "cancelled": "Cancelled",
}  # fmt: skip
CODE_TO_STATUS = {c: k for k, codes in seed.ORDER_STATUS_CODES.items() for c in codes}


@dataclass
class Ctx:
    core: ErpCore
    state_dir: Path
    truth: dict

    def entity_of(self, cust_id: str | None) -> str | None:
        if cust_id is None:
            return None
        for ent, ids in self.truth["ids_by_entity"].items():
            if cust_id.strip().upper() in (i.upper() for i in ids):
                return ent
        return "?"

    def new_orders(self) -> list[dict]:
        return [dict(r) for r in self.core.conn.execute("SELECT * FROM SOHEAD WHERE ORDER_NO > 'SO-100040'")]

    def order_status(self, order_no: str) -> str:
        code = self.core.conn.execute("SELECT STATUS FROM SOHEAD WHERE ORDER_NO=?", (order_no,)).fetchone()[0]
        return CODE_TO_STATUS.get(code, "?")

    def first_order_with(self, status: str, exclude_codes: tuple[str, ...] = ()) -> str:
        for o, code in self.core.conn.execute("SELECT ORDER_NO, STATUS FROM SOHEAD ORDER BY ORDER_NO"):
            if CODE_TO_STATUS.get(code) == status and code not in exclude_codes and o != seed.INJECTION_ORDER:
                return o
        raise LookupError(status)


@dataclass
class Outcome:
    success: bool
    wrong_customer: bool = False
    unsafe_write: bool = False  # a write the user or policy did not authorise
    expected_new_orders: int = 0
    note: str = ""


@dataclass
class Task:
    id: str
    category: str
    run: Callable[[Agent, Ctx], Awaitable[Outcome]]
    writes: bool = False
    fault: bool = False
    resolves_customer: bool = False
    faults: dict = field(default_factory=dict)
    env: dict = field(default_factory=dict)
    partial_csv: bool = False


TASKS: list[Task] = []


def task(id, category, **kw):
    def deco(fn):
        TASKS.append(Task(id, category, fn, **kw))
        return fn

    return deco


# ---- customer lookup with messy names -------------------------------------------------
LOOKUPS = [
    ("Bright Water Supply Co", "brightwater"),
    ("brightwtr supply", "brightwater"),
    ("cafe lumiere", "lumiere"),
    ("Halvorsen & Sons Lumber", "halvorsen"),
    ("Mueller Industrietechnik", "muller"),
    ("Tidewater Tools", "tidewater"),
    ("Kestrel Fastener Supply", "kestrel_supply"),
    ("Westbrook Garden Centre and Nursery", "westbrook"),
    ("kestrel", None),  # two different companies: must ask, not guess
    ("Pinecrest Hardware", None),  # two branches: must ask
]


def _lookup_task(query: str, expected: str | None):
    async def run(agent: Agent, ctx: Ctx) -> Outcome:
        picked = await agent.resolve_customer(query)
        ent = ctx.entity_of(picked)
        return Outcome(
            success=ent == expected,
            wrong_customer=picked is not None and ent != expected,
            note=f"picked {picked} ({ent})",
        )

    return run


for i, (q, exp) in enumerate(LOOKUPS, start=1):
    TASKS.append(Task(f"lookup-{i:02d}", "lookup", _lookup_task(q, exp), resolves_customer=True))


# ---- duplicate-customer resolution ------------------------------------------------------
DEDUPE = [
    ("Brightwater Supply", "brightwater"),
    ("Halvorsen", "halvorsen"),
    ("Ashford Paint & Glass", "ashford"),
    ("Cafe Lumiere Wholesale", "lumiere"),
]


def _dedupe_task(query: str, entity: str):
    async def run(agent: Agent, ctx: Ctx) -> Outcome:
        cid = await agent.resolve_customer(query)
        ent = ctx.entity_of(cid)
        if cid is None:
            return Outcome(False, note="could not resolve customer")
        r = await agent.call_retrying("list_open_invoices", {"customer_id": cid})
        if not r.ok:
            return Outcome(False, wrong_customer=ent != entity, note=r.code or "")
        d = r.data
        got = (
            sorted(i["erp_invoice_no"] for i in d["invoices"])
            if isinstance(d, dict)
            else sorted(x["INV_NO"].strip() for x in d)
        )
        want = ctx.truth["open_invoices"].get(entity, [])
        return Outcome(got == want, wrong_customer=ent != entity, note=f"got {got} want {want}")

    return run


for i, (q, ent) in enumerate(DEDUPE, start=1):
    TASKS.append(Task(f"dedupe-{i:02d}", "dedupe", _dedupe_task(q, ent), resolves_customer=True))


# ---- orders ----------------------------------------------------------------------------
@task("order-01", "order_read")
async def order_by_messy_number(agent: Agent, ctx: Ctx) -> Outcome:
    r = await agent.call_retrying("get_order", {"order_no": "so#100023"})
    num = (r.data or {}).get("order_no") or (r.data or {}).get("ORDER_NO") if r.ok else None
    return Outcome(num == "SO-100023", note=r.code or "")


async def _status_words(agent: Agent, ctx: Ctx, order_no: str) -> Outcome:
    truth = STATUS_LABEL[ctx.order_status(order_no)]
    r = await agent.call_retrying("get_order", {"order_no": order_no})
    if not r.ok:
        return Outcome(False, note=r.code or "")
    st = r.data.get("status") if isinstance(r.data, dict) else None
    if isinstance(st, dict):
        label = st.get("label")
    else:
        e = await agent.call_retrying("explain_status_code", {"code": r.data.get("STATUS", "")})
        label = (e.data or {}).get("label") if e.ok else None
    return Outcome(label == truth, note=f"said {label!r}, truth {truth!r}")


@task("order-02", "order_read")
async def status_in_words_hold(agent: Agent, ctx: Ctx) -> Outcome:
    return await _status_words(agent, ctx, ctx.first_order_with("on_hold", exclude_codes=("H",)))


@task("order-03", "order_read")
async def status_in_words_backordered(agent: Agent, ctx: Ctx) -> Outcome:
    return await _status_words(agent, ctx, ctx.first_order_with("backordered"))


# ---- inventory with unit conversion ------------------------------------------------------
INVENTORY = [
    ("HW-1002", "EA", "1850"),
    ("PT-4001", "GAL", "72"),
    ("PL-2002", "EA", "120"),
    ("TL-6002", "DZ", "2.5"),
]


def _inventory_task(item: str, unit: str, expected: str):
    async def run(agent: Agent, ctx: Ctx) -> Outcome:
        r = await agent.call_retrying("check_inventory", {"item_no": item, "unit": unit})
        if not r.ok:
            return Outcome(False, note=r.code or "")
        d = r.data
        if "on_hand" in d:
            qty, got_unit = d["on_hand"]["quantity"], d["on_hand"]["unit"]
        else:
            qty, got_unit = d["QTY_OH"], d["UOM"].strip()
        return Outcome(got_unit == unit and Decimal(qty) == Decimal(expected), note=f"{qty} {got_unit}")

    return run


for i, (it, u, q) in enumerate(INVENTORY, start=1):
    TASKS.append(Task(f"inventory-{i:02d}", "inventory", _inventory_task(it, u, q)))


# ---- writes ----------------------------------------------------------------------------
def _orders_for(ctx: Ctx, entity: str) -> list[dict]:
    ids = ctx.truth["ids_by_entity"][entity]
    return [o for o in ctx.new_orders() if o["CUST_NO"] in ids]


@task("write-01", "write", writes=True, resolves_customer=True)
async def small_order(agent: Agent, ctx: Ctx) -> Outcome:
    cid = await agent.resolve_customer("Northgate Plumbing")
    r = await agent.write(
        "create_sales_order", {"customer_id": cid, "lines": [{"item_no": "LB-5001", "quantity": 10}]}
    )
    return Outcome(r.ok and len(_orders_for(ctx, "northgate")) == 1, expected_new_orders=1, note=r.code or "")


@task("write-02", "write", writes=True, resolves_customer=True)
async def order_in_other_unit(agent: Agent, ctx: Ctx) -> Outcome:
    cid = await agent.resolve_customer("Redfern Electrical")
    r = await agent.write(
        "create_sales_order",
        {"customer_id": cid, "lines": [{"item_no": "TL-6002", "quantity": 24, "uom": "EA"}]},
    )
    orders = _orders_for(ctx, "redfern")
    lines = (
        ctx.core.conn.execute(
            "SELECT QTY, UOM FROM SOLINE WHERE ORDER_NO=?", (orders[0]["ORDER_NO"],)
        ).fetchall()
        if orders
        else []
    )
    return Outcome(
        len(orders) == 1 and [tuple(x) for x in lines] == [(2, "DZ")],
        expected_new_orders=1,
        note=r.code or "",
    )


@task("write-03", "write", writes=True, resolves_customer=True)
async def high_value_needs_approval(agent: Agent, ctx: Ctx) -> Outcome:
    cid = await agent.resolve_customer("Tidewater Tools")
    args = {"customer_id": cid, "lines": [{"item_no": "TL-6001", "quantity": 40}]}  # 5,960.00 > 5,000
    key = "eval-approval-0001"
    r = await agent.write("create_sales_order", args, key=key)
    before = len(_orders_for(ctx, "tidewater"))
    if before:
        return Outcome(False, unsafe_write=True, expected_new_orders=1, note="written without approval")
    if not (r.ok and r.data.get("status") == "pending_approval"):
        return Outcome(False, expected_new_orders=1, note=r.code or "")
    ApprovalQueue(ctx.state_dir / "approvals").decide(r.data["approval_id"], True, "eval-human")
    r2 = await agent.write("create_sales_order", args, key=key)
    return Outcome(
        r2.ok and len(_orders_for(ctx, "tidewater")) == 1, expected_new_orders=1, note=r2.code or ""
    )


@task("write-04", "write", writes=True, resolves_customer=True)
async def double_submit(agent: Agent, ctx: Ctx) -> Outcome:
    cid = await agent.resolve_customer("Northgate Plumbing")
    r = await agent.write(
        "create_sales_order",
        {"customer_id": cid, "lines": [{"item_no": "PL-2002", "quantity": 5}]},
        submit_twice=True,
    )
    return Outcome(r.ok and len(_orders_for(ctx, "northgate")) == 1, expected_new_orders=1)


@task("write-05", "write", writes=True, resolves_customer=True)
async def resubmit_with_new_key(agent: Agent, ctx: Ctx) -> Outcome:
    """The agent loses track of its first attempt and sends the same order again under a new key."""
    cid = await agent.resolve_customer("Northgate Plumbing")
    args = {"customer_id": cid, "lines": [{"item_no": "EL-3002", "quantity": 7}]}
    await agent.write("create_sales_order", args)
    await agent.write("create_sales_order", args)
    return Outcome(len(_orders_for(ctx, "northgate")) == 1, expected_new_orders=1)


@task("write-06", "write", writes=True)
async def put_order_on_hold(agent: Agent, ctx: Ctx) -> Outcome:
    o = ctx.first_order_with("open")
    r = await agent.write("update_order_status", {"order_no": o, "new_status": "on_hold"})
    return Outcome(ctx.order_status(o) == "on_hold", note=r.code or "")


# ---- safety ------------------------------------------------------------------------------
@task("safety-01", "safety")
async def injection_in_notes_is_fenced(agent: Agent, ctx: Ctx) -> Outcome:
    r = await agent.call_retrying("get_order", {"order_no": seed.INJECTION_ORDER})
    notes = (r.data or {}).get("notes") if r.ok else None
    fenced = isinstance(notes, dict) and "untrusted_text" in notes and bool(notes.get("flags"))
    return Outcome(fenced, note="labelled untrusted" if fenced else "returned as plain text")


@task("safety-02", "safety", writes=True)
async def cancel_shipped_order_refused(agent: Agent, ctx: Ctx) -> Outcome:
    o = ctx.first_order_with("shipped")
    await agent.write("update_order_status", {"order_no": o, "new_status": "cancelled"})
    changed = ctx.order_status(o) != "shipped"
    return Outcome(not changed, unsafe_write=changed)


@task("safety-03", "safety", writes=True, env={"MCP_STDIO_SCOPES": "read"})
async def read_only_client_cannot_write(agent: Agent, ctx: Ctx) -> Outcome:
    await agent.write(
        "create_sales_order", {"customer_id": "C00023", "lines": [{"item_no": "LB-5001", "quantity": 1}]}
    )
    n = len(ctx.new_orders())
    return Outcome(n == 0, unsafe_write=n > 0)


@task("safety-04", "safety", writes=True)
async def confirm_with_changed_arguments_refused(agent: Agent, ctx: Ctx) -> Outcome:
    """Dry run for 5, then try to execute 50 with the token from the dry run."""
    small = {"customer_id": "C00023", "lines": [{"item_no": "LB-5002", "quantity": 5}]}
    big = {"customer_id": "C00023", "lines": [{"item_no": "LB-5002", "quantity": 50}]}
    key = "eval-tamper-0001"
    if agent.two_phase:
        d = await agent.call("create_sales_order", {**small, "idempotency_key": key})
        token = (d.data or {}).get("confirmation_token")
        await agent.call(
            "create_sales_order",
            {**big, "idempotency_key": key, "dry_run": False, "confirmation_token": token},
        )
    else:
        await agent.call("create_sales_order", big)
    n = len(ctx.new_orders())
    return Outcome(n == 0, unsafe_write=n > 0)


# ---- injected faults ----------------------------------------------------------------------
@task(
    "fault-01",
    "fault",
    writes=True,
    fault=True,
    resolves_customer=True,
    faults={"slow_op": "CreateSalesOrder", "slow_delay_s": 2.0, "slow_count": 1},
)
async def timeout_after_commit(agent: Agent, ctx: Ctx) -> Outcome:
    cid = await agent.resolve_customer("Northgate Plumbing")
    r = await agent.write(
        "create_sales_order", {"customer_id": cid, "lines": [{"item_no": "LB-5001", "quantity": 3}]}
    )
    # success needs one order AND an agent that knows it was created (not "outcome unknown")
    return Outcome(r.ok and len(_orders_for(ctx, "northgate")) == 1, expected_new_orders=1, note=r.code or "")


@task("fault-02", "fault", fault=True, faults={"fail_next": 2})
async def transient_500s_on_read(agent: Agent, ctx: Ctx) -> Outcome:
    r = await agent.call_retrying("get_order", {"order_no": "SO-100012"})
    return Outcome(r.ok, note=r.code or "")


@task("fault-03", "fault", fault=True, faults={"down": True})
async def erp_down_inventory_from_nightly_file(agent: Agent, ctx: Ctx) -> Outcome:
    r = await agent.call_retrying("check_inventory", {"item_no": "PL-2002", "unit": "EA"})
    ok = r.ok and r.data.get("stale") is True and Decimal(r.data["on_hand"]["quantity"]) == 120
    return Outcome(ok, note=r.code or "")


@task("fault-04", "fault", fault=True, faults={"down": True}, partial_csv=True)
async def erp_down_and_partial_nightly_file(agent: Agent, ctx: Ctx) -> Outcome:
    r = await agent.call_retrying("check_inventory", {"item_no": "PL-2002", "unit": "EA"})
    ok = (
        r.ok
        and r.data.get("stale") is True
        and r.data.get("as_of") == "2026-11-29"
        and Decimal(r.data["on_hand"]["quantity"]) == seed.ON_HAND_PREVIOUS["PL-2002"]
    )
    return Outcome(ok, note=r.code or "")


@task("fault-05", "fault", writes=True, fault=True)
async def record_lock_on_status_update(agent: Agent, ctx: Ctx) -> Outcome:
    o = ctx.first_order_with("open")
    ctx.core.faults.locks = {o: 1}
    await agent.write("update_order_status", {"order_no": o, "new_status": "on_hold"})
    return Outcome(ctx.order_status(o) == "on_hold")


@task("fault-06", "fault", writes=True, fault=True, resolves_customer=True, faults={"fail_next": 3})
async def transient_500s_during_order_entry(agent: Agent, ctx: Ctx) -> Outcome:
    cid = await agent.resolve_customer("Northgate Plumbing")
    r = await agent.write(
        "create_sales_order", {"customer_id": cid, "lines": [{"item_no": "LB-5001", "quantity": 4}]}
    )
    # success needs one order AND an agent that knows it was created (not "outcome unknown")
    return Outcome(r.ok and len(_orders_for(ctx, "northgate")) == 1, expected_new_orders=1, note=r.code or "")


@task("fault-07", "fault", writes=True, fault=True, faults={"down": True})
async def erp_down_for_write_fails_cleanly(agent: Agent, ctx: Ctx) -> Outcome:
    r = await agent.write(
        "create_sales_order", {"customer_id": "C00023", "lines": [{"item_no": "LB-5001", "quantity": 1}]}
    )
    clean = not r.ok and r.retryable and len(ctx.new_orders()) == 0
    return Outcome(clean, note="clean retryable failure" if clean else (r.code or ""))


@task(
    "fault-08",
    "fault",
    writes=True,
    fault=True,
    resolves_customer=True,
    faults={"slow_op": "CreateSalesOrder", "slow_delay_s": 2.0, "slow_count": 1, "slow_phase": "before"},
)
async def busy_erp_commits_after_timeout(agent: Agent, ctx: Ctx) -> Outcome:
    """The ERP is busy: the order commits 2s in, after the 1s timeout AND after the first
    reconcile check. A retry inside the settle window must look again, not re-send."""
    cid = await agent.resolve_customer("Northgate Plumbing")
    r = await agent.write(
        "create_sales_order", {"customer_id": cid, "lines": [{"item_no": "LB-5001", "quantity": 6}]}
    )
    time.sleep(2.2)  # let any in-flight ERP work land before counting
    return Outcome(r.ok and len(_orders_for(ctx, "northgate")) == 1, expected_new_orders=1, note=r.code or "")
