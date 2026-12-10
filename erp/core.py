"""The legacy ERP's business logic, as it is (and as we are not allowed to change it).

Known behaviour the MCP layer has to live with:
* `create_sales_order` is NOT idempotent: every call makes a new order number.
* `update_order_status` accepts any code and does no transition check.
* `search_customers` is an exact, upper-case prefix match on the padded CHAR(30) name.
* Records can be locked by another (simulated) user session.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from . import seed


class ErpFault(Exception):
    """A business fault the ERP reports as a SOAP Fault."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class FaultConfig:
    """Switchable fault modes. All counters are consumed as requests arrive."""

    latency_ms: int = 0
    fail_next: int = 0  # plain HTTP 500 HTML page, before any processing
    fail_ops: list[str] = field(default_factory=list)  # empty = any operation
    down: bool = False  # drop the connection without a response
    slow_op: str = ""  # operation to slow down
    slow_delay_s: float = 0.0
    slow_count: int = 0
    slow_phase: str = "after"  # "after": commit, then reply late; "before": commit late too
    locks: dict[str, int] = field(default_factory=dict)  # order no -> attempts left (-1 = forever)
    partial_csv: bool = False  # next nightly inventory file is cut off mid-write

    def to_dict(self) -> dict:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


class ErpCore:
    def __init__(self, db_path: str | Path = ":memory:", seed_value: int = seed.SEED):
        self.db_path = str(db_path)
        self.seed_value = seed_value
        self.lock = threading.RLock()
        self.faults = FaultConfig()
        self.stats = {"requests": 0, "create_calls": 0, "status_updates": 0}
        self.conn = self._open(fresh=True)

    def _open(self, fresh: bool) -> sqlite3.Connection:
        if fresh and self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            Path(self.db_path).unlink(missing_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        seed.build(conn, self.seed_value)
        return conn

    def reset(self) -> None:
        with self.lock:
            self.conn.close()
            self.conn = self._open(fresh=True)
            self.faults = FaultConfig()
            self.stats = {"requests": 0, "create_calls": 0, "status_updates": 0}

    def ground_truth(self) -> dict:
        with self.lock:
            return seed.ground_truth(self.conn)

    # ---- reads -----------------------------------------------------------------
    def _rows(self, sql: str, *args) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args)]

    def list_customers(self, page: int, page_size: int) -> tuple[list[dict], int]:
        page_size = max(1, min(page_size, 25))  # the legacy screen caps pages at 25
        total = self._rows("SELECT COUNT(*) AS N FROM CUSTMAST")[0]["N"]
        rows = self._rows(
            "SELECT * FROM CUSTMAST ORDER BY rowid LIMIT ? OFFSET ?", page_size, (page - 1) * page_size
        )
        return rows, total

    def search_customers(self, prefix: str) -> list[dict]:
        return self._rows(
            "SELECT * FROM CUSTMAST WHERE CUST_NAME LIKE ? ORDER BY rowid", prefix.upper() + "%"
        )

    def get_customer(self, cust_no: str) -> dict:
        rows = self._rows("SELECT * FROM CUSTMAST WHERE CUST_NO = ?", cust_no)
        if not rows:
            raise ErpFault("E-CUST", f"CUSTOMER {cust_no} NOT ON FILE")
        return rows[0]

    def get_order(self, order_no: str) -> dict:
        rows = self._rows("SELECT * FROM SOHEAD WHERE ORDER_NO = ?", order_no)
        if not rows:
            raise ErpFault("E-ORD", f"ORDER {order_no} NOT ON FILE")
        order = rows[0]
        order["LINES"] = self._rows("SELECT * FROM SOLINE WHERE ORDER_NO = ? ORDER BY LINE_NO", order_no)
        return order

    def list_orders(self, cust_no: str) -> list[dict]:
        return self._rows("SELECT * FROM SOHEAD WHERE CUST_NO = ? ORDER BY ORDER_NO", cust_no)

    def list_invoices(self, cust_no: str, open_only: bool) -> list[dict]:
        rows = self._rows("SELECT * FROM INVOICE WHERE CUST_NO = ? ORDER BY INV_NO", cust_no)
        if open_only:
            rows = [r for r in rows if r["STATUS"] not in ("P", "PD")]
        return rows

    def get_item(self, item_no: str) -> dict:
        rows = self._rows("SELECT * FROM ITEMMAST WHERE ITEM_NO = ?", item_no)
        if not rows:
            raise ErpFault("E-ITEM", f"ITEM {item_no} NOT ON FILE")
        return rows[0]

    def list_items(self) -> list[dict]:
        return self._rows("SELECT * FROM ITEMMAST ORDER BY ITEM_NO")

    def get_inventory(self, item_no: str) -> dict:
        rows = self._rows("SELECT * FROM INVBAL WHERE ITEM_NO = ?", item_no)
        if not rows:
            raise ErpFault("E-ITEM", f"ITEM {item_no} NOT ON FILE")
        return rows[0]

    # ---- writes ----------------------------------------------------------------
    def create_sales_order(self, cust_no: str, cust_po: str, lines: list[dict], notes: str) -> dict:
        """Not idempotent: same input twice gives two orders."""
        with self.lock:
            self.stats["create_calls"] += 1
            self.get_customer(cust_no)
            if not lines:
                raise ErpFault("E-LINE", "ORDER MUST HAVE AT LEAST ONE LINE")
            priced = []
            total = 0.0
            for i, ln in enumerate(lines, start=1):
                item = self.get_item(ln["ITEM_NO"])
                qty = int(ln["QTY"])
                if qty <= 0:
                    raise ErpFault("E-QTY", f"LINE {i} QTY MUST BE > 0")
                if ln.get("UOM", item["SELL_UOM"]) != item["SELL_UOM"]:
                    raise ErpFault("E-UOM", f"LINE {i} UOM MUST BE {item['SELL_UOM']}")
                price = float(item["UNIT_PRICE"].replace(",", ""))
                total += price * qty
                priced.append((i, item["ITEM_NO"], qty, item["SELL_UOM"], f"{price:.2f}"))
            n = self.conn.execute("SELECT VAL FROM SEQ WHERE NAME='SO'").fetchone()[0] + 1
            self.conn.execute("UPDATE SEQ SET VAL=? WHERE NAME='SO'", (n,))
            order_no = f"SO-{n}"
            self.conn.execute(
                "INSERT INTO SOHEAD VALUES (?,?,?,?,?,?,?,?)",
                (
                    order_no,
                    cust_no,
                    cust_po[:20],  # CUST_PO is CHAR(20); longer references are cut
                    date.today().strftime("%Y%m%d"),
                    "O",
                    notes[:200],
                    f"{total:.2f}",
                    "WEBSVC",
                ),
            )
            self.conn.executemany("INSERT INTO SOLINE VALUES (?,?,?,?,?,?)", [(order_no, *p) for p in priced])
            self.conn.commit()
            return {"ORDER_NO": order_no, "ORDER_TOTAL": f"{total:.2f}", "STATUS": "O"}

    def update_order_status(self, order_no: str, status: str) -> dict:
        with self.lock:
            self.stats["status_updates"] += 1
            left = self.faults.locks.get(order_no)
            if left is not None and left != 0:
                if left > 0:
                    self.faults.locks[order_no] = left - 1
                raise ErpFault("E-LOCK", f"RECORD {order_no} LOCKED BY USR0042")
            self.get_order(order_no)
            self.conn.execute("UPDATE SOHEAD SET STATUS=? WHERE ORDER_NO=?", (status[:4], order_no))
            self.conn.commit()
            return {"ORDER_NO": order_no, "STATUS": status[:4]}

    def count_orders(self) -> int:
        return self._rows("SELECT COUNT(*) AS N FROM SOHEAD")[0]["N"]
