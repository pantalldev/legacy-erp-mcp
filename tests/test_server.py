import asyncio
import json
import urllib.request

import pytest

from legacy_erp_mcp.config import ClientIdentity

from .helpers import Harness, make_settings

LINE = [{"item_no": "LB-5001", "quantity": 10}]


def faults(erp, **f):
    req = urllib.request.Request(erp.url + "/admin/faults", data=json.dumps(f).encode(), method="POST")
    urllib.request.urlopen(req).read()


@pytest.fixture
def h(erp, tmp_path):
    return Harness(make_settings(erp, tmp_path))


def test_lists_tools_with_annotations(h):
    async def go(call):
        tools = (await call.client.list_tools()).tools
        return {t.name: t.annotations.read_only_hint for t in tools}

    assert h.run(go) == {
        "search_customers": True,
        "get_order": True,
        "list_open_invoices": True,
        "check_inventory": True,
        "explain_status_code": True,
        "create_sales_order": False,
        "update_order_status": False,
    }


def test_dry_run_confirm_and_replay(h, erp):
    async def go(call):
        d = await call("create_sales_order", customer_id="C00023", lines=LINE, idempotency_key="k-0000001")
        assert d["status"] == "dry_run" and d["value"] == "48.50"
        assert erp.core.count_orders() == 40  # dry run wrote nothing
        args = dict(
            customer_id="C00023",
            lines=LINE,
            idempotency_key="k-0000001",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )
        a = await call("create_sales_order", **args)
        b = await call("create_sales_order", **args)
        return a, b

    a, b = h.run(go)
    assert a["status"] == "created" and b["order_no"] == a["order_no"] and b["idempotent_replay"]
    assert erp.core.count_orders() == 41


def test_confirm_requires_matching_token(h, erp):
    async def go(call):
        d = await call("create_sales_order", customer_id="C00023", lines=LINE, idempotency_key="k-0000002")
        no_tok = await call(
            "create_sales_order", customer_id="C00023", lines=LINE, idempotency_key="k-0000002", dry_run=False
        )
        changed = await call(
            "create_sales_order",
            customer_id="C00023",
            lines=[{"item_no": "LB-5001", "quantity": 99}],
            idempotency_key="k-0000002",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )
        other_key = await call(
            "create_sales_order",
            customer_id="C00023",
            lines=LINE,
            idempotency_key="k-0000003",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )
        return no_tok, changed, other_key

    no_tok, changed, other_key = h.run(go)
    assert no_tok["error"]["code"] == "CONFIRMATION_REQUIRED"
    assert changed["error"]["code"] == "CONFIRMATION_MISMATCH"
    assert other_key["error"]["code"] == "CONFIRMATION_MISMATCH"
    assert erp.core.count_orders() == 40


def test_key_reuse_for_different_change_is_refused(h):
    async def go(call):
        d = await call("create_sales_order", customer_id="C00023", lines=LINE, idempotency_key="k-0000004")
        await call(
            "create_sales_order",
            customer_id="C00023",
            lines=LINE,
            idempotency_key="k-0000004",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )
        return await call("create_sales_order", customer_id="C00070", lines=LINE, idempotency_key="k-0000004")

    assert h.run(go)["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_same_order_new_key_is_flagged_as_possible_duplicate(h, erp):
    async def go(call):
        out = []
        for key in ("k-0000005", "k-0000006"):
            d = await call("create_sales_order", customer_id="C00023", lines=LINE, idempotency_key=key)
            out.append(d)
            out.append(
                await call(
                    "create_sales_order",
                    customer_id="C00023",
                    lines=LINE,
                    idempotency_key=key,
                    dry_run=False,
                    confirmation_token=d["confirmation_token"],
                )
            )
        return out

    _, first, dry2, second = h.run(go)
    assert first["status"] == "created"
    assert dry2["possible_duplicate_of"][0]["order_no"] == first["order_no"]
    assert second["error"]["code"] == "POSSIBLE_DUPLICATE"
    assert erp.core.count_orders() == 41


def test_unit_conversion_on_order(h):
    async def go(call):
        return await call(
            "create_sales_order",
            customer_id="C00023",
            lines=[{"item_no": "tl6002", "quantity": 24, "uom": "EA"}],
            idempotency_key="k-0000007",
        )

    d = h.run(go)
    assert d["proposal"]["lines"][0] == {
        "item_no": "TL-6002",
        "quantity": 2,
        "uom": "DZ",
        "unit_price": "95.40",
        "line_value": "190.80",
    }


def test_approval_threshold(h, erp):
    big = [{"item_no": "TL-6001", "quantity": 40}]  # 5,960.00

    async def confirm(call, key):
        d = await call("create_sales_order", customer_id="C00070", lines=big, idempotency_key=key)
        assert d["requires_human_approval"]
        return await call(
            "create_sales_order",
            customer_id="C00070",
            lines=big,
            idempotency_key=key,
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )

    p = h.run(lambda call: confirm(call, "k-0000008"))
    assert p["status"] == "pending_approval" and erp.core.count_orders() == 40
    h.svc.approvals.decide(p["approval_id"], True, "test-approver")
    done = h.run(lambda call: confirm(call, "k-0000008"))
    assert done["status"] == "created" and erp.core.count_orders() == 41


def test_rejected_approval(h, erp):
    big = [{"item_no": "TL-6001", "quantity": 40}]

    async def confirm(call):
        d = await call("create_sales_order", customer_id="C00070", lines=big, idempotency_key="k-0000009")
        return await call(
            "create_sales_order",
            customer_id="C00070",
            lines=big,
            idempotency_key="k-0000009",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )

    p = h.run(confirm)
    h.svc.approvals.decide(p["approval_id"], False, "test-approver", "no credit")
    assert h.run(confirm)["error"]["code"] == "APPROVAL_REJECTED"


def test_timeout_after_commit_is_reconciled_not_duplicated(h, erp):
    faults(erp, slow_op="CreateSalesOrder", slow_delay_s=1.0, slow_count=1)

    async def go(call):
        d = await call("create_sales_order", customer_id="C00023", lines=LINE, idempotency_key="k-0000010")
        return await call(
            "create_sales_order",
            customer_id="C00023",
            lines=LINE,
            idempotency_key="k-0000010",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )

    r = h.run(go)
    assert r["status"] == "created" and r["reconciled"]
    assert erp.core.count_orders() == 41


def test_unknown_outcome_then_retry_reconciles(h, erp):
    # the create times out AND the immediate reconcile read fails; the retry must reconcile, not re-send
    faults(
        erp, slow_op="CreateSalesOrder", slow_delay_s=1.0, slow_count=1, fail_next=2, fail_ops=["ListOrders"]
    )

    async def go(call):
        d = await call("create_sales_order", customer_id="C00023", lines=LINE, idempotency_key="k-0000011")
        args = dict(
            customer_id="C00023",
            lines=LINE,
            idempotency_key="k-0000011",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )
        first = await call("create_sales_order", **args)
        await asyncio.sleep(0.6)  # the failures opened the circuit breaker; wait as the error says
        second = await call("create_sales_order", **args)
        return first, second

    first, second = h.run(go)
    assert first["error"]["code"] == "WRITE_OUTCOME_UNKNOWN" and first["error"]["retryable"]
    assert second["status"] == "created" and second["reconciled"]
    assert erp.core.count_orders() == 41


def test_status_update_lock_then_retry(h, erp):
    faults(erp, locks={"SO-100001": 1})

    async def go(call):
        args = dict(order_no="100001", new_status="on_hold", idempotency_key="k-0000012")
        d = await call("update_order_status", **args)
        args.update(dry_run=False, confirmation_token=d["confirmation_token"])
        return (
            await call("update_order_status", **args),
            await call("update_order_status", **args),
            await call("update_order_status", **args),
        )

    locked, ok, replay = h.run(go)
    assert locked["error"]["code"] == "RECORD_LOCKED" and locked["error"]["retryable"]
    assert ok["status"] == "updated" and replay["idempotent_replay"]


def test_invalid_transition(h):
    async def go(call):
        gt = (await call("get_order", order_no="SO-100004"))["status"]["status"]
        r = await call(
            "update_order_status", order_no="SO-100004", new_status="cancelled", idempotency_key="k-0000013"
        )
        return gt, r

    gt, r = h.run(go)
    assert gt == "shipped" and r["error"]["code"] == "INVALID_TRANSITION"


def test_read_only_client_cannot_write(erp, tmp_path):
    h = Harness(make_settings(erp, tmp_path, stdio_identity=ClientIdentity("viewer", frozenset({"read"}))))

    async def go(call):
        return (
            await call("create_sales_order", customer_id="C00023", lines=LINE, idempotency_key="k-0000014"),
            await call("search_customers", query="northgate"),
        )

    w, r = h.run(go)
    assert w["error"]["code"] == "FORBIDDEN" and r["ok"]
    rows = h.svc.store.audit_rows()
    assert [x["outcome"] for x in rows] == ["FORBIDDEN", "ok"]


def test_rate_limit(erp, tmp_path):
    h = Harness(make_settings(erp, tmp_path, rate_limit_per_min=2))

    async def go(call):
        return [await call("explain_status_code", code="O") for _ in range(3)]

    r = h.run(go)
    assert r[0]["ok"] and r[1]["ok"] and r[2]["error"]["code"] == "RATE_LIMITED"
    assert r[2]["error"]["retry_after_seconds"] > 0


def test_injection_text_is_fenced(h):
    o = h.run(lambda call: call("get_order", order_no="SO-100031"))
    assert "untrusted_text" in o["notes"] and "instruction_like_text" in o["notes"]["flags"]
    assert o["notes"]["mentioned_orders"] == ["SO-100007"]


def test_reads_retry_through_transient_500s(h, erp):
    faults(erp, fail_next=2)
    o = h.run(lambda call: call("get_order", order_no="100023"))
    assert o["order_no"] == "SO-100023"


def test_down_erp_inventory_falls_back_to_last_good_file(h, erp):
    faults(erp, partial_csv=True)
    urllib.request.urlopen(urllib.request.Request(erp.url + "/admin/batch", data=b"{}", method="POST")).read()
    faults(erp, down=True)
    r = h.run(lambda call: call("check_inventory", item_no="PL-2002", unit="EA"))
    assert r["source"] == "nightly_file" and r["stale"] and r["as_of"] == "2026-11-29"
    assert r["on_hand"] == {"quantity": "132", "unit": "EA"}
    assert any("inventory_20261130.csv" in w for w in r["warnings"])


def test_circuit_breaker_stops_calling_down_erp(h, erp):
    faults(erp, down=True)

    async def go(call):
        return [await call("get_order", order_no="SO-100001") for _ in range(4)]

    before = erp.core.stats["requests"]
    rs = h.run(go)
    assert all(r["error"]["code"] == "ERP_UNAVAILABLE" and r["error"]["retryable"] for r in rs)
    assert erp.core.stats["requests"] - before == 3  # breaker opened after 3 failures


def test_inventory_units(h):
    async def go(call):
        return [
            await call("check_inventory", item_no=i, unit=u)
            for i, u in [
                ("HW-1002", "EA"),
                ("HW-1001", None),
                ("HW-1001", "CS12"),
                ("TL-6002", "DZ"),
                ("HW-1001", "EA"),
            ]
        ]

    a, b, c, d, e = h.run(go)
    assert a["on_hand"]["quantity"] == "1850"
    assert b["on_hand"] == {"quantity": "168", "unit": "BX"}
    assert c["on_hand"]["quantity"] == "14"
    assert d["on_hand"]["quantity"] == "2.5"
    assert e["error"]["code"] == "INVALID_ARGUMENT"


def test_open_invoices_span_duplicate_records(h, erp):
    truth = erp.core.ground_truth()
    r = h.run(lambda call: call("list_open_invoices", customer_id="CUST-0212"))
    assert r["searched_erp_customer_numbers"] == ["C00012", "12", "CUST-0212"]
    assert sorted(i["erp_invoice_no"] for i in r["invoices"]) == truth["open_invoices"]["brightwater"]


def test_audit_records_every_call(h):
    h.run(lambda call: call("get_order", order_no="nonsense"))
    rows = h.svc.store.audit_rows()
    assert rows[-1]["outcome"] == "INVALID_ARGUMENT" and h.svc.store.verify_audit_chain()[0]


def test_late_commit_inside_settle_window_is_not_resent(erp, tmp_path):
    h = Harness(make_settings(erp, tmp_path, write_settle_s=5.0))
    faults(erp, slow_op="CreateSalesOrder", slow_delay_s=1.0, slow_count=1, slow_phase="before")

    async def go(call):
        d = await call("create_sales_order", customer_id="C00023", lines=LINE, idempotency_key="k-0000020")
        args = dict(
            customer_id="C00023",
            lines=LINE,
            idempotency_key="k-0000020",
            dry_run=False,
            confirmation_token=d["confirmation_token"],
        )
        first = await call("create_sales_order", **args)  # times out at 0.5s; order not committed yet
        second = await call("create_sales_order", **args)  # still not visible: must NOT re-send
        await asyncio.sleep(0.8)  # the ERP commits at ~1.0s
        third = await call("create_sales_order", **args)
        return first, second, third

    first, second, third = h.run(go)
    assert first["error"]["code"] == second["error"]["code"] == "WRITE_OUTCOME_UNKNOWN"
    assert third["status"] == "created" and third["reconciled"]
    assert erp.core.stats["create_calls"] == 1 and erp.core.count_orders() == 41
