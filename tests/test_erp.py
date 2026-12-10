"""The fake ERP must be awkward in exactly the ways the MCP layer is meant to handle."""

import json
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

import httpx
import pytest

from erp import batch, seed
from erp.soap import build_request


def call(erp, op, **params):
    r = httpx.post(erp.ws_url, content=build_request(op, params), timeout=5)
    return r


def admin(erp, path, body=None):
    req = urllib.request.Request(
        erp.url + path,
        data=json.dumps(body).encode() if body is not None else None,
        method="POST" if body is not None else "GET",
    )
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def test_responses_are_latin1_and_names_fixed_width(erp):
    r = call(erp, "GetCustomer", CustNo="C00131")
    assert r.status_code == 200
    assert b"ISO-8859-1" in r.content[:60]
    assert "Café".encode("latin-1") in r.content  # not valid UTF-8
    with pytest.raises(UnicodeDecodeError):
        r.content.decode("utf-8")
    name = ET.fromstring(r.content).find(".//CUST_NAME").text
    assert len(name) == 30 and name.endswith(" ")


def test_long_names_are_truncated(erp):
    name = ET.fromstring(call(erp, "GetCustomer", CustNo="C00078").content).find(".//CUST_NAME").text
    assert name == "WESTBROOK GARDEN CENTRE AND NU"


def test_search_is_exact_uppercase_prefix_only(erp):
    found = ET.fromstring(call(erp, "SearchCustomers", NamePrefix="brightwater").content).findall(
        ".//CUST_NO"
    )
    assert [e.text for e in found] == ["C00012", "12"]  # misses the BRIGHTWTR spelling
    assert (
        ET.fromstring(call(erp, "SearchCustomers", NamePrefix="Bright Water").content).findall(".//ROW") == []
    )


def test_create_order_is_not_idempotent(erp):
    params = dict(CustNo="C00023", CustPO="X1", Lines=[{"ItemNo": "LB-5001", "Qty": 2}])
    a = ET.fromstring(call(erp, "CreateSalesOrder", **params).content).find(".//ORDER_NO").text
    b = ET.fromstring(call(erp, "CreateSalesOrder", **params).content).find(".//ORDER_NO").text
    assert a != b
    assert admin(erp, "/admin/stats")["orders"] == 42


def test_business_errors_are_soap_faults_with_500(erp):
    r = call(erp, "GetOrder", OrderNo="100023")  # needs the SO- prefix
    assert r.status_code == 500
    assert b"E-ORD" in r.content and b"Fault" in r.content


def test_fault_fail_next_returns_html_500(erp):
    admin(erp, "/admin/faults", {"fail_next": 1})
    r = call(erp, "GetItem", ItemNo="HW-1001")
    assert r.status_code == 500 and b"<html>" in r.content
    assert call(erp, "GetItem", ItemNo="HW-1001").status_code == 200


def test_fault_down_drops_connection(erp):
    admin(erp, "/admin/faults", {"down": True})
    with pytest.raises(httpx.RemoteProtocolError):
        call(erp, "GetItem", ItemNo="HW-1001")


def test_fault_slow_commits_before_replying(erp):
    admin(erp, "/admin/faults", {"slow_op": "CreateSalesOrder", "slow_delay_s": 0.5, "slow_count": 1})
    with pytest.raises(httpx.ReadTimeout):
        httpx.post(
            erp.ws_url,
            content=build_request(
                "CreateSalesOrder", {"CustNo": "C00023", "Lines": [{"ItemNo": "LB-5001", "Qty": 1}]}
            ),
            timeout=0.2,
        )
    assert admin(erp, "/admin/stats")["orders"] == 41  # committed even though the caller timed out


def test_record_lock(erp):
    admin(erp, "/admin/faults", {"locks": {"SO-100001": 1}})
    r = call(erp, "UpdateOrderStatus", OrderNo="SO-100001", StatusCode="H")
    assert r.status_code == 500 and b"E-LOCK" in r.content
    assert call(erp, "UpdateOrderStatus", OrderNo="SO-100001", StatusCode="H").status_code == 200


def test_nightly_files_and_partial_fault(erp, tmp_path):
    files = sorted(p.name for p in erp.drop_dir.iterdir())
    assert files == [
        "inventory_20261129.csv",
        "inventory_20261130.csv",
        "pricelist_20261129.txt",
        "pricelist_20261130.txt",
    ]
    good = (erp.drop_dir / "inventory_20261130.csv").read_bytes().decode("latin-1")
    assert good.rstrip().endswith(f"TRL;{len(seed.ITEMS)}")
    admin(erp, "/admin/faults", {"partial_csv": True})
    admin(erp, "/admin/batch", {})
    cut = (erp.drop_dir / "inventory_20261130.csv").read_bytes().decode("latin-1")
    assert "TRL;" not in cut and len(cut) < len(good)
    assert not list(erp.drop_dir.glob("*.part"))


def test_pricelist_is_fixed_width():
    line = batch.pricelist_txt(seed.BUSINESS_DATE).decode("latin-1").splitlines()[0]
    assert len(line) == 10 + 30 + 4 + 9 + 8
    assert line[44:53] == "000000975"


def test_seed_is_reproducible(tmp_path):
    from erp.core import ErpCore

    a, b = ErpCore(), ErpCore()
    dump = lambda c: list(c.conn.iterdump())  # noqa: E731
    assert dump(a) == dump(b)


def test_admin_unknown_fault_rejected(erp):
    with pytest.raises(urllib.error.HTTPError):
        admin(erp, "/admin/faults", {"explode": True})
