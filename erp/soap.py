"""SOAP-style XML envelope handling for the legacy ERP.

Requests and responses look like SOAP 1.1. Responses are encoded ISO-8859-1 (Latin-1),
as the original system does, and business errors come back as SOAP Faults with HTTP 500.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET

from .core import ErpCore, ErpFault

SOAP_NS = "http://schemas.xmlsoap.org/soap/envelope/"
ERP_NS = "urn:legacy-erp:v1"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_request(body: bytes) -> tuple[str, dict]:
    """Return (operation, params). `Lines` becomes a list of dicts."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise ErpFault("E-XML", f"MALFORMED REQUEST: {e}") from e
    body_el = next((c for c in root if _local(c.tag) == "Body"), None)
    if body_el is None or len(body_el) == 0:
        raise ErpFault("E-XML", "NO SOAP BODY")
    op_el = body_el[0]
    params: dict = {}
    for child in op_el:
        name = _local(child.tag)
        if name == "Lines":
            params["Lines"] = [{_local(f.tag): (f.text or "") for f in line} for line in child]
        else:
            params[name] = child.text or ""
    return _local(op_el.tag), params


def _record(parent: ET.Element, tag: str, rec: dict) -> None:
    el = ET.SubElement(parent, tag)
    for k, v in rec.items():
        if isinstance(v, list):
            group = ET.SubElement(el, k)
            for sub in v:
                _record(group, k[:-1] if k.endswith("S") else "ROW", sub)
        else:
            ET.SubElement(el, k).text = "" if v is None else str(v)


def envelope(op: str, payload: ET.Element | None = None) -> bytes:
    env = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(env, f"{{{SOAP_NS}}}Body")
    resp = ET.SubElement(body, f"{{{ERP_NS}}}{op}Response")
    if payload is not None:
        resp.append(payload)
    return ET.tostring(env, encoding="ISO-8859-1", xml_declaration=True)


def fault(code: str, message: str) -> bytes:
    env = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(env, f"{{{SOAP_NS}}}Body")
    f = ET.SubElement(body, f"{{{SOAP_NS}}}Fault")
    ET.SubElement(f, "faultcode").text = "soapenv:Server"
    ET.SubElement(f, "faultstring").text = message
    detail = ET.SubElement(f, "detail")
    ET.SubElement(detail, f"{{{ERP_NS}}}ErrorCode").text = code
    return ET.tostring(env, encoding="ISO-8859-1", xml_declaration=True)


def _list(tag: str, rows: list[dict], **attrs: str) -> ET.Element:
    el = ET.Element(tag, {k: str(v) for k, v in attrs.items()})
    for r in rows:
        _record(el, "ROW", r)
    return el


def _one(tag: str, rec: dict) -> ET.Element:
    holder = ET.Element("_")
    _record(holder, tag, rec)
    return holder[0]


def dispatch(core: ErpCore, op: str, p: dict) -> bytes:
    """Run one operation. Raises ErpFault for business errors."""
    if op == "ListCustomers":
        rows, total = core.list_customers(int(p.get("Page") or 1), int(p.get("PageSize") or 25))
        return envelope(op, _list("Customers", rows, total=total))
    if op == "SearchCustomers":
        return envelope(op, _list("Customers", core.search_customers(p.get("NamePrefix", ""))))
    if op == "GetCustomer":
        return envelope(op, _one("Customer", core.get_customer(p.get("CustNo", ""))))
    if op == "GetOrder":
        return envelope(op, _one("Order", core.get_order(p.get("OrderNo", ""))))
    if op == "ListOrders":
        return envelope(op, _list("Orders", core.list_orders(p.get("CustNo", ""))))
    if op == "ListInvoices":
        rows = core.list_invoices(p.get("CustNo", ""), (p.get("OpenOnly") or "N").upper() == "Y")
        return envelope(op, _list("Invoices", rows))
    if op == "GetItem":
        return envelope(op, _one("Item", core.get_item(p.get("ItemNo", ""))))
    if op == "ListItems":
        return envelope(op, _list("Items", core.list_items()))
    if op == "GetInventory":
        return envelope(op, _one("Inventory", core.get_inventory(p.get("ItemNo", ""))))
    if op == "CreateSalesOrder":
        lines = [
            {
                "ITEM_NO": ln.get("ItemNo", ""),
                "QTY": ln.get("Qty") or "0",
                **({"UOM": ln["Uom"]} if ln.get("Uom") else {}),
            }
            for ln in p.get("Lines", [])
        ]
        res = core.create_sales_order(p.get("CustNo", ""), p.get("CustPO", ""), lines, p.get("Notes", ""))
        return envelope(op, _one("Result", res))
    if op == "UpdateOrderStatus":
        res = core.update_order_status(p.get("OrderNo", ""), p.get("StatusCode", ""))
        return envelope(op, _one("Result", res))
    raise ErpFault("E-OP", f"UNKNOWN OPERATION {op}")


def build_request(op: str, params: dict) -> bytes:
    """Client-side helper: build a request envelope (used by the MCP client and tests)."""
    env = ET.Element(f"{{{SOAP_NS}}}Envelope")
    body = ET.SubElement(env, f"{{{SOAP_NS}}}Body")
    op_el = ET.SubElement(body, f"{{{ERP_NS}}}{op}")
    for k, v in params.items():
        if k == "Lines":
            lines_el = ET.SubElement(op_el, f"{{{ERP_NS}}}Lines")
            for ln in v:
                line_el = ET.SubElement(lines_el, f"{{{ERP_NS}}}Line")
                for lk, lv in ln.items():
                    ET.SubElement(line_el, f"{{{ERP_NS}}}{lk}").text = str(lv)
        else:
            ET.SubElement(op_el, f"{{{ERP_NS}}}{k}").text = str(v)
    return ET.tostring(env, encoding="utf-8", xml_declaration=True)
