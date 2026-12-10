"""Write side: safe-by-design actions against a non-idempotent ERP.

Flow for every write:
  1. dry run (the default): validate, price, build the canonical proposal, and return it with
     a confirmation token bound to (proposal, idempotency key, client).
  2. confirmed call: same arguments + the token + dry_run=false.
       - idempotency key seen and completed  -> return the stored result (no second write)
       - key seen but outcome unknown        -> reconcile with the ERP first
       - value above threshold               -> queue for human approval; write only once approved
       - otherwise                           -> one write to the ERP, tagged so it can be found again
A write whose reply is lost (timeout) is marked `unknown` and reconciled by looking for the
tag in the ERP, never by sending it again blindly.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
from dataclasses import dataclass
from decimal import Decimal

from . import mapping as m
from .approvals import ApprovalQueue
from .config import ClientIdentity
from .erp_client import ErpClient, ErpError, record, rows
from .errors import ToolFailure, invalid
from .repository import ErpRepository, erp_failure
from .store import StateStore
from .tokens import ConfirmationTokens, TokenError, canonical_hash

_KEY = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
DUPLICATE_WINDOW_S = 24 * 3600
MAX_LINES = 50
MAX_QTY = 10_000
ALLOWED_TRANSITIONS = {
    "open": {"on_hold", "cancelled"},
    "on_hold": {"open", "cancelled"},
    "backordered": {"on_hold", "cancelled"},
}


def erp_tag(client_id: str, key: str) -> str:
    return "mcp:" + hashlib.sha256(f"{client_id}\x00{key}".encode()).hexdigest()[:16]


@dataclass
class LineIn:
    item_no: str
    quantity: int
    uom: str | None = None


class WriteService:
    def __init__(
        self,
        client: ErpClient,
        repo: ErpRepository,
        store: StateStore,
        approvals: ApprovalQueue,
        tokens: ConfirmationTokens,
        approval_threshold: Decimal,
        settle_s: float = 10.0,
    ):
        self.client = client
        self.repo = repo
        self.store = store
        self.approvals = approvals
        self.tokens = tokens
        self.threshold = approval_threshold
        self.settle_s = settle_s
        self._key_locks: dict[tuple[str, str], asyncio.Lock] = {}

    def _lock(self, who: ClientIdentity, key: str) -> asyncio.Lock:
        return self._key_locks.setdefault((who.client_id, key), asyncio.Lock())

    @staticmethod
    def _check_key(key: str) -> None:
        if not key or not _KEY.match(key):
            raise invalid("idempotency_key must be 8-128 chars of letters, digits, _ . : -")

    # ---- shared confirm/idempotency plumbing --------------------------------------------
    async def _prepare(
        self, who: ClientIdentity, key: str, proposal: dict, dry_run: bool, token: str | None
    ) -> tuple[str, dict | None]:
        """Returns (binding hash, early result). An early result ends the call."""
        proposal_hash = canonical_hash(proposal)
        binding = canonical_hash({"p": proposal_hash, "k": key})
        prior = self.store.get_key(who.client_id, key)
        if prior and prior["request_hash"] != proposal_hash:
            raise ToolFailure(
                "IDEMPOTENCY_KEY_REUSED",
                "This idempotency key was already used for a different change.",
                hint="Use a new idempotency key for a new change; reuse a key only to retry the same change.",
                details={"previous_status": prior["status"]},
            )
        if prior and prior["status"] == "completed":
            return binding, {**prior["result"], "idempotent_replay": True}
        if dry_run:
            return binding, None
        if not token:
            raise ToolFailure(
                "CONFIRMATION_REQUIRED",
                "A confirmed write needs the confirmation_token from a dry run of this exact change.",
                hint="Call again with dry_run=true, show the proposal to the user, then confirm with the token.",
            )
        try:
            self.tokens.verify(token, binding, who.client_id)
        except TokenError as e:
            raise ToolFailure(
                e.code,
                str(e),
                hint="Run a fresh dry run with exactly the arguments you intend to execute.",
            ) from e
        return binding, None

    def _dry_run_result(
        self, who: ClientIdentity, binding: str, proposal: dict, value: Decimal, extra: dict
    ) -> dict:
        token, exp = self.tokens.issue(binding, who.client_id)
        needs_approval = value > self.threshold
        proposal_hash = canonical_hash(proposal)
        dupes = [
            d
            for d in self.store.completed_with_hash(proposal_hash, DUPLICATE_WINDOW_S)
            if d["client_id"] == who.client_id
        ]
        out = {
            "status": "dry_run",
            "proposal": proposal,
            "value": str(value),
            "currency": "USD",
            "requires_human_approval": needs_approval,
            "approval_threshold": str(self.threshold),
            "confirmation_token": token,
            "token_expires_at": exp,
            "next_step": "Show this proposal to the user. If they agree, call again with the same arguments, "
            "dry_run=false and this confirmation_token.",
            **extra,
        }
        if dupes:
            out["warning"] = "An identical change was already made recently under another idempotency key."
            out["possible_duplicate_of"] = [d["result"] for d in dupes]
        return out

    async def _approval_gate(
        self, who: ClientIdentity, proposal: dict, value: Decimal, reason: str
    ) -> dict | None:
        if value <= self.threshold:
            return None
        ph = canonical_hash(proposal)
        state, rec = self.approvals.status(ph)
        if state == "approved":
            return None
        if state == "rejected":
            raise ToolFailure(
                "APPROVAL_REJECTED",
                f"A human rejected this change ({rec.get('decided_by')}: {rec.get('decision_note') or 'no note'}).",
                hint="Tell the user it was rejected. Do not retry.",
            )
        aid = (
            rec["approval_id"]
            if state == "pending"
            else self.approvals.submit(ph, proposal, who.client_id, reason)
        )
        return {
            "status": "pending_approval",
            "approval_id": aid,
            "value": str(value),
            "approval_threshold": str(self.threshold),
            "message": "Value is above the approval threshold. Nothing was written. A human must approve it.",
            "next_step": "Tell the user it is waiting for approval. Once approved, repeat this exact call "
            "(same arguments and idempotency key; run a new dry run if the token has expired).",
        }

    # ---- create sales order ---------------------------------------------------------------
    async def create_sales_order(
        self,
        who: ClientIdentity,
        customer_id: str,
        lines: list[LineIn],
        idempotency_key: str,
        customer_po: str = "",
        notes: str = "",
        dry_run: bool = True,
        confirmation_token: str | None = None,
        allow_duplicate: bool = False,
    ) -> dict:
        self._check_key(idempotency_key)
        if not lines or len(lines) > MAX_LINES:
            raise invalid(f"an order needs 1 to {MAX_LINES} lines")
        if len(customer_po) > 20:
            raise invalid("customer_po is at most 20 characters (ERP field width)")
        if len(notes) > 150:
            raise invalid("notes are at most 150 characters")
        ent = await self.repo.resolve_customer(customer_id)
        items = await self.repo.items()
        priced, value = [], Decimal("0.00")
        for i, ln in enumerate(lines, start=1):
            try:
                key = m.normalize_item_no(ln.item_no)
            except m.MappingError as e:
                raise invalid(f"line {i}: {e}") from e
            it = items.get(key)
            if it is None:
                raise invalid(f"line {i}: item {key} does not exist")
            if not isinstance(ln.quantity, int) or not 0 < ln.quantity <= MAX_QTY:
                raise invalid(f"line {i}: quantity must be a whole number from 1 to {MAX_QTY}")
            sell = it["sell_uom"]
            qty = ln.quantity
            uom = (ln.uom or sell).strip().upper()
            if uom != sell:
                # convert e.g. 24 EA of an item sold by the DZ into 2 DZ, only if exact
                try:
                    base = m.to_base_units(qty, uom) if uom != it["base_unit"] else Decimal(qty)
                    per_sell = m.to_base_units(1, sell)
                except m.MappingError as e:
                    raise invalid(f"line {i}: {e}") from e
                if base % per_sell:
                    raise invalid(f"line {i}: {qty} {uom} is not a whole number of {sell}", sell_uom=sell)
                qty = int(base / per_sell)
            line_value = (it["unit_price"] * qty).quantize(Decimal("0.01"))
            value += line_value
            priced.append(
                {
                    "item_no": key,
                    "quantity": qty,
                    "uom": sell,
                    "unit_price": str(it["unit_price"]),
                    "line_value": str(line_value),
                }
            )
        proposal = {
            "action": "create_sales_order",
            "customer_id": ent.customer_id,
            "customer_name": ent.name,
            "erp_customer_no": ent.customer_id,  # orders are always written to the primary record
            "lines": priced,
            "customer_po": customer_po.strip(),
            "notes": notes.strip(),
        }
        async with self._lock(who, idempotency_key):
            binding, early = await self._prepare(who, idempotency_key, proposal, dry_run, confirmation_token)
            if early is not None:
                return early
            if dry_run:
                return self._dry_run_result(who, binding, proposal, value, {})
            ph = canonical_hash(proposal)
            if not allow_duplicate:
                dupes = [
                    d
                    for d in self.store.completed_with_hash(ph, DUPLICATE_WINDOW_S)
                    if d["client_id"] == who.client_id
                ]
                if dupes:
                    raise ToolFailure(
                        "POSSIBLE_DUPLICATE",
                        "An identical order was created recently under a different idempotency key.",
                        hint="If you are retrying, reuse the original idempotency key. If the user really wants "
                        "a second identical order, confirm with them and pass allow_duplicate=true.",
                        details={"existing": [d["result"] for d in dupes]},
                    )
            pending = await self._approval_gate(who, proposal, value, f"order value {value} USD")
            if pending:
                return pending
            tag = erp_tag(who.client_id, idempotency_key)
            prior = self.store.get_key(who.client_id, idempotency_key)
            if prior and prior["status"] in ("unknown", "in_flight"):
                found = await self._find_order_by_tag(ent, tag)
                if found:
                    result = {"status": "created", "order_no": found, "value": str(value), "reconciled": True}
                    self.store.finish(who.client_id, idempotency_key, "completed", result)
                    return {**result, "idempotent_replay": True}
                # Not there yet. The ERP may still be working on the first attempt, so do not
                # re-send until the settle window since that attempt has passed.
                wait = self.settle_s - (self.store.clock() - prior["updated"])
                if wait > 0:
                    raise self._unknown(wait)
            self.store.begin(who.client_id, idempotency_key, ph, tag)
            note_field = f"[{tag}] {notes.strip()}".strip()
            try:
                el = await self.client.write(
                    "CreateSalesOrder",
                    CustNo=ent.customer_id,
                    CustPO=customer_po.strip(),
                    Notes=note_field,
                    Lines=[{"ItemNo": p["item_no"], "Qty": p["quantity"], "Uom": p["uom"]} for p in priced],
                )
            except ErpError as e:
                if e.kind == "fault":
                    self.store.finish(who.client_id, idempotency_key, "failed", {"error": e.fault_code})
                    raise erp_failure(e) from e
                # Outcome unknown: the ERP may have committed. Try to find out right away.
                self.store.finish(who.client_id, idempotency_key, "unknown", None)
                found = None
                with contextlib.suppress(ErpError):
                    found = await self._find_order_by_tag(ent, tag)
                if found:
                    result = {"status": "created", "order_no": found, "value": str(value), "reconciled": True}
                    self.store.finish(who.client_id, idempotency_key, "completed", result)
                    return result
                raise self._unknown(self.settle_s) from e
            res = record(el)
            result = {"status": "created", "order_no": res["ORDER_NO"], "value": str(value)}
            self.store.finish(who.client_id, idempotency_key, "completed", result)
            self.repo.invalidate()
            return result

    @staticmethod
    def _unknown(wait_s: float) -> ToolFailure:
        return ToolFailure(
            "WRITE_OUTCOME_UNKNOWN",
            "The ERP did not confirm the order, and it is not visible in the ERP yet.",
            retryable=True,
            retry_after_s=max(0.5, wait_s),
            hint="Retry with the SAME idempotency_key and confirmation_token after retry_after_seconds. The "
            "server looks for the order before it writes again, so a retry cannot create a duplicate "
            "within the settle window. Tell the user the outcome is not yet known.",
        )

    async def _find_order_by_tag(self, ent: m.CustomerEntity, tag: str) -> str | None:
        for cid in ent.erp_ids:
            for r in rows(await self.client.read("ListOrders", CustNo=cid)):
                if f"[{tag}]" in (r.get("NOTES") or ""):
                    return r["ORDER_NO"].strip()
        return None

    # ---- update order status ---------------------------------------------------------------
    async def update_order_status(
        self,
        who: ClientIdentity,
        order_no: str,
        new_status: str,
        idempotency_key: str,
        reason: str = "",
        dry_run: bool = True,
        confirmation_token: str | None = None,
    ) -> dict:
        self._check_key(idempotency_key)
        if new_status not in m.WRITE_CODE:
            raise invalid(f"new_status must be one of {sorted(m.WRITE_CODE)}")
        if len(reason) > 200:
            raise invalid("reason is at most 200 characters")
        try:
            ono = m.normalize_order_no(order_no)
        except m.MappingError as e:
            raise invalid(str(e)) from e
        prior = self.store.get_key(who.client_id, idempotency_key)
        if prior and prior["status"] == "completed":
            done = prior["result"] or {}
            if done.get("order_no") == ono and done.get("to") == new_status:
                return {**done, "idempotent_replay": True}
        try:
            current = record(await self.client.read("GetOrder", OrderNo=ono))
        except ErpError as e:
            raise erp_failure(e, ono) from e
        cur = m.order_status(current["STATUS"])
        value = m.parse_money(current["ORDER_TOTAL"])
        proposal = {
            "action": "update_order_status",
            "order_no": ono,
            "from_status": cur["status"],
            "to_status": new_status,
            "reason": reason.strip(),
        }
        async with self._lock(who, idempotency_key):
            binding, early = await self._prepare(who, idempotency_key, proposal, dry_run, confirmation_token)
            if early is not None:
                return early
            if cur["status"] == new_status:
                return {"status": "unchanged", "order_no": ono, "order_status": cur}
            if new_status not in ALLOWED_TRANSITIONS.get(cur["status"], set()):
                raise ToolFailure(
                    "INVALID_TRANSITION",
                    f"An order that is {cur['label']} cannot be changed to {new_status}.",
                    hint="Only open, on-hold and backordered orders can change status here.",
                    details={"current_status": cur},
                )
            # Cancelling is the destructive one: big cancellations need a human.
            gated_value = value if new_status == "cancelled" else Decimal("0")
            if dry_run:
                return self._dry_run_result(who, binding, proposal, gated_value, {"order_value": str(value)})
            pending = await self._approval_gate(who, proposal, gated_value, f"cancel order worth {value} USD")
            if pending:
                return pending
            self.store.begin(who.client_id, idempotency_key, canonical_hash(proposal), ono)
            try:
                await self.client.write("UpdateOrderStatus", OrderNo=ono, StatusCode=m.WRITE_CODE[new_status])
            except ErpError as e:
                if e.kind == "fault":
                    self.store.finish(who.client_id, idempotency_key, "failed", {"error": e.fault_code})
                    raise erp_failure(e, ono) from e
                self.store.finish(who.client_id, idempotency_key, "unknown", None)
                try:
                    now = m.order_status(record(await self.client.read("GetOrder", OrderNo=ono))["STATUS"])
                except ErpError:
                    now = None
                if now and now["status"] == new_status:
                    result = {
                        "status": "updated",
                        "order_no": ono,
                        "from": cur["status"],
                        "to": new_status,
                        "reconciled": True,
                    }
                    self.store.finish(who.client_id, idempotency_key, "completed", result)
                    return result
                raise ToolFailure(
                    "WRITE_OUTCOME_UNKNOWN",
                    "The ERP did not confirm the status change.",
                    retryable=True,
                    retry_after_s=2.0,
                    hint="Retry with the same idempotency_key and confirmation_token.",
                ) from e
            result = {"status": "updated", "order_no": ono, "from": cur["status"], "to": new_status}
            self.store.finish(who.client_id, idempotency_key, "completed", result)
            return result
