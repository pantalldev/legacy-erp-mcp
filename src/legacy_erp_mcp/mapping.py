"""Turn the legacy ERP's raw fields into clean, typed values.

Every rule here is documented in docs/mapping-rules.md and unit-tested in
tests/test_mapping.py. The rules are deliberately strict: a value that does not match a
known pattern raises `MappingError` instead of being guessed.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher


class MappingError(ValueError):
    pass


# ---- dates -------------------------------------------------------------------------
_DATE_FORMATS = [
    (re.compile(r"^\d{8}$"), "%Y%m%d"),  # 20261103
    (re.compile(r"^\d{2}/\d{2}/\d{2}$"), "%m/%d/%y"),  # 11/03/26 (US order, 2-digit year)
    (re.compile(r"^\d{2}-[A-Za-z]{3}-\d{4}$"), "%d-%b-%Y"),  # 03-NOV-2026
]


def parse_date(raw: str) -> date:
    """Parse the three legacy date formats. Two-digit years follow Python's pivot (69 -> 1969)."""
    s = (raw or "").strip()
    for pattern, fmt in _DATE_FORMATS:
        if pattern.match(s):
            try:
                return datetime.strptime(s.title() if "-" in s else s, fmt).date()
            except ValueError as e:
                raise MappingError(f"bad date {raw!r}: {e}") from e
    raise MappingError(f"unrecognised date format {raw!r}")


# ---- money -------------------------------------------------------------------------
def parse_money(raw: str) -> Decimal:
    """'1,234.5' / '1234.50' / '12' -> Decimal with 2 places."""
    s = (raw or "").strip().replace(",", "").replace("$", "")
    if not re.fullmatch(r"-?\d+(\.\d+)?", s):
        raise MappingError(f"bad amount {raw!r}")
    try:
        return Decimal(s).quantize(Decimal("0.01"))
    except InvalidOperation as e:  # pragma: no cover - regex already guards this
        raise MappingError(f"bad amount {raw!r}") from e


# ---- units -------------------------------------------------------------------------
_UOM_FIXED = {"EA": 1, "GAL": 1, "BX": 1, "PK": 1, "DZ": 12}
_UOM_PACK = re.compile(r"^(CS|BX|PK)(\d{1,3})$")


def uom_factor(code: str) -> int:
    """How many base units one `code` holds. Base unit = the item's smallest sellable unit.

    EA, GAL, BX, PK = 1; DZ = 12; CS12 / BX50 / PK3 = the number after the code.
    A bare 'CS' (case of unknown size) is refused rather than guessed.
    """
    c = (code or "").strip().upper()
    if c in _UOM_FIXED:
        return _UOM_FIXED[c]
    m = _UOM_PACK.match(c)
    if m:
        return int(m.group(2))
    raise MappingError(f"unknown unit of measure {code!r}")


def to_base_units(qty: int | Decimal, uom: str) -> Decimal:
    return Decimal(qty) * uom_factor(uom)


def base_unit_name(sell_uom: str) -> str:
    """What one base unit is called: the sell unit when it holds one (EA, GAL, BX),
    otherwise 'EA' (PK3 is three EA, DZ is twelve EA)."""
    c = sell_uom.strip().upper()
    return c if uom_factor(c) == 1 else "EA"


def convert_from_base(base_qty: Decimal, unit: str, base_unit: str) -> Decimal:
    """Express a base-unit quantity in `unit`. 'EA' is only accepted for items counted in EA."""
    u = unit.strip().upper()
    if u == base_unit:
        return base_qty
    if u in ("EA", "GAL", "BX", "PK") and u != base_unit:
        raise MappingError(f"item is counted in {base_unit}, not {u}")
    f = uom_factor(u)
    return (base_qty / f).quantize(Decimal("0.01")).normalize()


_WEIGHT_TO_KG = {
    "KG": Decimal("1"),
    "G": Decimal("0.001"),
    "LB": Decimal("0.45359237"),
    "OZ": Decimal("0.028349523125"),
}


def parse_weight_kg(raw: str) -> Decimal:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(KG|G|LB|OZ)\s*", (raw or "").upper())
    if not m:
        raise MappingError(f"bad weight {raw!r}")
    return (Decimal(m.group(1)) * _WEIGHT_TO_KG[m.group(2)]).quantize(Decimal("0.001"))


# ---- identifiers -------------------------------------------------------------------
_ORDER_REF = re.compile(r"(?i)\b(?:SO|S/O|ORDER)?\s*[-#:]?\s*(1\d{5})\b")


def normalize_order_no(raw: str) -> str:
    """'so 100023', '100023', 'SO#100023', 'SO-100023' -> 'SO-100023'."""
    s = (raw or "").strip()
    m = re.fullmatch(r"(?i)(?:SO|S/O|ORDER)?\s*[-#:]?\s*(\d{6})", s)
    if not m:
        raise MappingError(f"not an order number {raw!r}")
    return f"SO-{m.group(1)}"


def normalize_item_no(raw: str) -> str:
    """'hw1001', 'HW 1001', 'hw-1001' -> 'HW-1001'."""
    m = re.fullmatch(r"([A-Za-z]{2})\s*-?\s*(\d{4})", (raw or "").strip())
    if not m:
        raise MappingError(f"not an item number {raw!r}")
    return f"{m.group(1).upper()}-{m.group(2)}"


def normalize_invoice_no(raw: str) -> str:
    m = re.fullmatch(r"(?i)(?:INV)?\s*-?\s*(\d{5})", (raw or "").strip())
    if not m:
        raise MappingError(f"not an invoice number {raw!r}")
    return f"INV-{m.group(1)}"


def extract_order_refs(text: str) -> list[str]:
    """Order numbers mentioned in free text, normalised, in order of appearance, unique."""
    seen: list[str] = []
    for m in _ORDER_REF.finditer(text or ""):
        ref = f"SO-{m.group(1)}"
        if ref not in seen:
            seen.append(ref)
    return seen


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits


def normalize_postcode(raw: str) -> str:
    return (raw or "").strip()[:5]


def clean_text(raw: str) -> str:
    """Strip CHAR padding and collapse runs of whitespace."""
    return re.sub(r"\s+", " ", (raw or "")).strip()


# ---- status codes ------------------------------------------------------------------
ORDER_STATUS = {
    "open": ("Open", "Entered and not yet shipped; can be changed.", ["O", "OP", "OPEN", "10"]),
    "on_hold": (
        "On hold",
        "Stopped, usually for credit or a customer query; will not ship.",
        ["H", "HLD", "20"],
    ),
    "backordered": ("Backordered", "Waiting for stock on at least one line.", ["B", "BO", "25"]),
    "shipped": ("Shipped", "Goods have left the warehouse; invoice raised or pending.", ["S", "SHP", "30"]),
    "closed": ("Closed", "Shipped and fully invoiced; read only.", ["C", "CLS", "40"]),
    "cancelled": ("Cancelled", "Will not be fulfilled; read only.", ["X", "CAN", "99"]),
}
INVOICE_STATUS = {
    "unpaid": ("Unpaid", ["U", "UNPD"]),
    "partial": ("Partly paid", ["PP", "PART"]),
    "paid": ("Paid", ["P", "PD"]),
}
_ORDER_CODE = {c: k for k, (_, _, codes) in ORDER_STATUS.items() for c in codes}
_INVOICE_CODE = {c: k for k, (_, codes) in INVOICE_STATUS.items() for c in codes}
# The code the MCP layer writes for each state (the legacy screens' own one-letter codes).
WRITE_CODE = {"open": "O", "on_hold": "H", "cancelled": "X"}


def order_status(code: str) -> dict:
    c = (code or "").strip().upper()
    key = _ORDER_CODE.get(c)
    if key is None:
        return {
            "code": c,
            "status": "unknown",
            "label": "Unknown",
            "meaning": "Code not in the mapping table.",
        }
    label, meaning, codes = ORDER_STATUS[key]
    return {"code": c, "status": key, "label": label, "meaning": meaning, "equivalent_codes": codes}


def invoice_status(code: str) -> str:
    c = (code or "").strip().upper()
    if c not in _INVOICE_CODE:
        raise MappingError(f"unknown invoice status {code!r}")
    return _INVOICE_CODE[c]


# ---- names and fuzzy matching ------------------------------------------------------
NAME_WIDTH = 30  # CUST_NAME is CHAR(30)
_STOP = {"co", "company", "inc", "ltd", "llc", "corp", "corporation", "the", "and", "of"}


def _ascii_fold(s: str) -> str:
    s = s.replace("ß", "ss")
    return "".join(ch for ch in unicodedata.normalize("NFKD", s) if not unicodedata.combining(ch))


def name_tokens(name: str) -> list[str]:
    s = _ascii_fold(name).casefold().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return [t for t in s.split() if t not in _STOP]


def _ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def name_similarity(query: str, name: str) -> float:
    """0..1. Max of a whole-string ratio (handles 'bright water' vs 'brightwater', 'brightwtr')
    and a token score that weighs query coverage above record coverage (so 'kestrel' matches
    every Kestrel equally and is therefore ambiguous)."""
    q, r = name_tokens(query), name_tokens(name)
    if not q or not r:
        return 0.0
    whole = _ratio("".join(q), "".join(r))
    # A query that is a prefix of the name is a strong signal ('okonkwo'). The name being a
    # prefix of the query only counts when the name filled CHAR(30), i.e. was cut off.
    qs, rs = "".join(q), "".join(r)
    if len(qs) >= 6 and rs.startswith(qs):
        whole = max(whole, 0.9)
    elif len(rs) >= 6 and qs.startswith(rs) and len(name.strip()) >= NAME_WIDTH:
        whole = max(whole, 0.95)
    q_cov = sum(max(_ratio(t, u) for u in r) for t in q) / len(q)
    r_cov = sum(max(_ratio(u, t) for t in q) for u in r) / len(r)
    token = 0.7 * q_cov + 0.3 * r_cov
    return round(max(whole, token), 3)


@dataclass
class CustomerRecord:
    erp_id: str
    name: str
    phone: str
    postcode: str
    created: date


@dataclass
class CustomerEntity:
    customer_id: str  # the primary (oldest) record's ERP id
    name: str
    erp_ids: list[str]
    phone: str
    postcode: str
    records: list[CustomerRecord] = field(default_factory=list)


def _display_name(records: list[CustomerRecord]) -> str:
    # Prefer a record keyed in mixed case (it keeps accents and '&'), else title-case the primary.
    mixed = [r.name for r in records if r.name != r.name.upper()]
    return mixed[0] if mixed else records[0].name.title()


def cluster_customers(records: list[CustomerRecord], name_threshold: float = 0.88) -> list[CustomerEntity]:
    """Group duplicate records. Two records are the same customer when their phone numbers
    match, or when their names are near-identical AND they share a 5-digit postcode.
    Similar names alone are never enough (two real 'Kestrel' companies exist)."""
    parent = list(range(len(records)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(records):
        for j in range(i + 1, len(records)):
            b = records[j]
            same_phone = len(a.phone) == 10 and a.phone == b.phone
            same_place = a.postcode == b.postcode and name_similarity(a.name, b.name) >= name_threshold
            if same_phone or same_place:
                parent[find(j)] = find(i)

    groups: dict[int, list[CustomerRecord]] = {}
    for i, r in enumerate(records):
        groups.setdefault(find(i), []).append(r)
    out = []
    for members in groups.values():
        members.sort(key=lambda r: (r.created, r.erp_id))
        primary = members[0]
        out.append(
            CustomerEntity(
                customer_id=primary.erp_id,
                name=_display_name(members),
                erp_ids=[m.erp_id for m in members],
                phone=primary.phone,
                postcode=primary.postcode,
                records=members,
            )
        )
    out.sort(key=lambda e: e.customer_id)
    return out


def rank_customers(query: str, entities: list[CustomerEntity], min_score: float = 0.6) -> dict:
    """Fuzzy search over de-duplicated customers with a confidence and a verdict.

    verdict: 'confident' (top >= 0.8 and clear of the runner-up by >= 0.08),
             'ambiguous' (two or more candidates too close to call),
             'weak' (best match below 0.8: confirm with a human), or 'no_match'.
    """
    q = query.strip()
    scored = []
    for e in entities:
        if q and (q.upper() in (i.upper() for i in e.erp_ids)):
            s = 1.0
        else:
            s = max(name_similarity(q, r.name) for r in e.records)
        if s >= min_score:
            scored.append((s, e))
    scored.sort(key=lambda t: (-t[0], t[1].customer_id))
    if not scored:
        verdict = "no_match"
    else:
        top = scored[0][0]
        gap = top - scored[1][0] if len(scored) > 1 else 1.0
        if gap < 0.08:
            verdict = "ambiguous"
        elif top >= 0.8:
            verdict = "confident"
        else:
            verdict = "weak"
    return {"verdict": verdict, "matches": scored}
