"""Nightly batch files dropped into a folder that stands in for an SFTP exchange.

This is a SIMULATED SFTP drop: a local directory. Files are written to a `.part` name and
renamed into place (an atomic rename on the same filesystem), so readers never see a file
while it is being written. The `partial_csv` fault models the legacy job crashing part way
through a file anyway (the real-world case: the upstream job wrote a short file and exited
"successfully"), so the file is complete on disk but missing rows and its trailer.

Formats, as the legacy system emits them:
* inventory_YYYYMMDD.csv: Latin-1, `;` delimited, header row, `TRL;<count>` trailer.
* pricelist_YYYYMMDD.txt: fixed width, Latin-1, implied two decimals, no header.
    ITEM_NO(10) DESC(30) UOM(4) PRICE(9, implied 2dp) EFFDATE(8, YYYYMMDD)
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path

from . import seed
from .core import ErpCore


def _atomic_write(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def inventory_csv(rows: list[tuple[str, str, int, str, str]], truncate: bool = False) -> bytes:
    lines = ["ITEM_NO;WHSE;QTY_OH;UOM;LAST_CNT"]
    lines += [f"{i};{w};{q};{u};{d}" for i, w, q, u, d in rows]
    if truncate:
        keep = lines[: 1 + len(rows) // 2]
        # cut the last kept row in half, like a write that stopped mid-record
        keep[-1] = keep[-1][: max(3, len(keep[-1]) // 2)]
        return ("\r\n".join(keep)).encode("latin-1")
    lines.append(f"TRL;{len(rows)}")
    return ("\r\n".join(lines) + "\r\n").encode("latin-1")


def pricelist_txt(eff: date) -> bytes:
    out = []
    for item_no, desc, uom, _, price, _ in seed.ITEMS:
        out.append(f"{item_no:<10}{desc[:30]:<30}{uom:<4}{round(price * 100):09d}{eff:%Y%m%d}")
    return ("\r\n".join(out) + "\r\n").encode("latin-1")


def write_nightly(core: ErpCore, drop_dir: str | Path, business_date: date = seed.BUSINESS_DATE) -> list[str]:
    """Write yesterday's and today's files. Today's inventory is cut short if the fault is on."""
    drop = Path(drop_dir)
    drop.mkdir(parents=True, exist_ok=True)
    written = []
    prev = business_date - timedelta(days=1)
    stock_uom = {i[0]: i[3] for i in seed.ITEMS}
    for d, on_hand, truncate in (
        (prev, seed.ON_HAND_PREVIOUS, False),
        (business_date, None, core.faults.partial_csv),
    ):
        if on_hand is None:
            rows = [
                (r["ITEM_NO"], r["WHSE"], r["QTY_OH"], r["UOM"], f"{d:%Y%m%d}")
                for r in core._rows("SELECT * FROM INVBAL ORDER BY ITEM_NO")
            ]
        else:
            rows = [(k, "01", v, stock_uom[k], f"{d:%Y%m%d}") for k, v in sorted(on_hand.items())]
        p = drop / f"inventory_{d:%Y%m%d}.csv"
        _atomic_write(p, inventory_csv(rows, truncate=truncate))
        written.append(p.name)
        p = drop / f"pricelist_{d:%Y%m%d}.txt"
        _atomic_write(p, pricelist_txt(d))
        written.append(p.name)
    core.faults.partial_csv = False
    return written
