"""Read the nightly inventory files from the (simulated) SFTP drop folder.

A file is only trusted if its header is right, every row parses, and the `TRL;<n>` trailer
matches the row count. A file that fails any check is skipped and the next older file is
used, with a warning naming the rejected file. Results always carry `as_of`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .mapping import MappingError, parse_date, uom_factor

HEADER = "ITEM_NO;WHSE;QTY_OH;UOM;LAST_CNT"
_NAME = re.compile(r"^inventory_(\d{8})\.csv$")


@dataclass
class InventorySnapshot:
    as_of: date
    file: str
    rows: dict[str, dict]  # item_no -> {"qty_stock": int, "stock_uom": str, "whse": str}
    warnings: list[str] = field(default_factory=list)


def parse_inventory_file(path: Path) -> InventorySnapshot:
    m = _NAME.match(path.name)
    if not m:
        raise MappingError(f"{path.name}: not an inventory file name")
    text = path.read_bytes().decode("latin-1")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines or lines[0].strip() != HEADER:
        raise MappingError(f"{path.name}: bad or missing header")
    if not lines[-1].startswith("TRL;"):
        raise MappingError(f"{path.name}: no trailer record (file is incomplete)")
    body = lines[1:-1]
    try:
        expected = int(lines[-1].split(";", 1)[1])
    except ValueError as e:
        raise MappingError(f"{path.name}: bad trailer {lines[-1]!r}") from e
    if expected != len(body):
        raise MappingError(f"{path.name}: trailer says {expected} rows, file has {len(body)}")
    rows: dict[str, dict] = {}
    for n, ln in enumerate(body, start=2):
        parts = ln.split(";")
        if len(parts) != 5:
            raise MappingError(f"{path.name}:{n}: expected 5 fields, got {len(parts)}")
        item, whse, qty, uom, _ = parts
        uom_factor(uom)  # validates the unit
        if not qty.strip().lstrip("-").isdigit():
            raise MappingError(f"{path.name}:{n}: bad quantity {qty!r}")
        rows[item.strip()] = {"qty_stock": int(qty), "stock_uom": uom.strip(), "whse": whse.strip()}
    return InventorySnapshot(as_of=parse_date(m.group(1)), file=path.name, rows=rows)


def latest_valid_snapshot(drop_dir: Path) -> InventorySnapshot | None:
    warnings: list[str] = []
    files = sorted((p for p in Path(drop_dir).glob("inventory_*.csv") if _NAME.match(p.name)), reverse=True)
    for p in files:
        try:
            snap = parse_inventory_file(p)
        except (MappingError, OSError) as e:
            warnings.append(f"skipped {p.name}: {e}")
            continue
        snap.warnings = warnings
        return snap
    return None


_PRICE_NAME = re.compile(r"^pricelist_(\d{8})\.txt$")


def parse_pricelist(path: Path) -> dict[str, dict]:
    """Fixed width: ITEM_NO(10) DESC(30) UOM(4) PRICE(9, implied 2dp) EFFDATE(8)."""
    out: dict[str, dict] = {}
    for n, ln in enumerate(path.read_bytes().decode("latin-1").splitlines(), start=1):
        if not ln.strip():
            continue
        if len(ln) != 61:
            raise MappingError(f"{path.name}:{n}: expected 61 chars, got {len(ln)}")
        item, desc, uom, price, eff = ln[0:10], ln[10:40], ln[40:44], ln[44:53], ln[53:61]
        if not price.isdigit():
            raise MappingError(f"{path.name}:{n}: bad price {price!r}")
        uom_factor(uom)
        out[item.strip()] = {
            "description": desc.strip(),
            "sell_uom": uom.strip(),
            "unit_price_cents": int(price),
            "effective": parse_date(eff).isoformat(),
        }
    return out


def latest_pricelist(drop_dir: Path) -> dict[str, dict]:
    for p in sorted(Path(drop_dir).glob("pricelist_*.txt"), reverse=True):
        if _PRICE_NAME.match(p.name):
            try:
                return parse_pricelist(p)
            except (MappingError, OSError):
                continue
    return {}
