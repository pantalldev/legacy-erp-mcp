"""Local state for the MCP layer (SQLite): idempotency keys and the audit log.

The audit table is append-only: SQLite triggers abort any UPDATE or DELETE, and each row
carries the SHA-256 of the previous row so a rewrite of history is detectable
(`verify_audit_chain`). It records every tool call, including refused ones.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS idempotency (
    client_id TEXT NOT NULL,
    idem_key TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    status TEXT NOT NULL,            -- in_flight | completed | failed | unknown
    erp_ref TEXT NOT NULL,           -- tag written into the ERP record for reconciliation
    result TEXT,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY (client_id, idem_key)
);
CREATE INDEX IF NOT EXISTS idem_by_hash ON idempotency (request_hash, status);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    client_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    args TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""

GENESIS = "0" * 64


def _row_hash(prev: str, ts: float, client: str, tool: str, args: str, outcome: str, detail: str) -> str:
    payload = json.dumps([prev, ts, client, tool, args, outcome, detail], separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


class StateStore:
    def __init__(self, path: str | Path, clock=time.time):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    # ---- idempotency -------------------------------------------------------------
    def get_key(self, client_id: str, key: str) -> dict | None:
        with self._lock:
            r = self.conn.execute(
                "SELECT * FROM idempotency WHERE client_id=? AND idem_key=?", (client_id, key)
            ).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["result"] = json.loads(d["result"]) if d["result"] else None
        return d

    def begin(self, client_id: str, key: str, request_hash: str, erp_ref: str) -> None:
        """Claim a key (insert or re-arm a failed one) as in flight."""
        now = self.clock()
        with self._lock:
            self.conn.execute(
                "INSERT INTO idempotency VALUES (?,?,?,?,?,?,?,?) "
                "ON CONFLICT(client_id, idem_key) DO UPDATE SET status='in_flight', updated=excluded.updated",
                (client_id, key, request_hash, "in_flight", erp_ref, None, now, now),
            )

    def finish(self, client_id: str, key: str, status: str, result: dict | None) -> None:
        with self._lock:
            self.conn.execute(
                "UPDATE idempotency SET status=?, result=?, updated=? WHERE client_id=? AND idem_key=?",
                (
                    status,
                    json.dumps(result, default=str) if result is not None else None,
                    self.clock(),
                    client_id,
                    key,
                ),
            )

    def completed_with_hash(self, request_hash: str, since_s: float) -> list[dict]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT client_id, idem_key, result FROM idempotency "
                "WHERE request_hash=? AND status='completed' AND updated>=?",
                (request_hash, self.clock() - since_s),
            ).fetchall()
        return [
            {"client_id": r[0], "idempotency_key": r[1], "result": json.loads(r[2] or "null")} for r in rows
        ]

    # ---- audit -------------------------------------------------------------------
    def audit(self, client_id: str, tool: str, args: dict, outcome: str, detail: dict | None = None) -> None:
        a = json.dumps(args, sort_keys=True, default=str)
        d = json.dumps(detail or {}, sort_keys=True, default=str)
        with self._lock:
            last = self.conn.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            prev = last[0] if last else GENESIS
            ts = round(self.clock(), 6)
            h = _row_hash(prev, ts, client_id, tool, a, outcome, d)
            self.conn.execute(
                "INSERT INTO audit (ts, client_id, tool, args, outcome, detail, prev_hash, hash) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (ts, client_id, tool, a, outcome, d, prev, h),
            )

    def audit_rows(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.conn.execute("SELECT * FROM audit ORDER BY seq")]

    def verify_audit_chain(self) -> tuple[bool, int | None]:
        """(ok, first bad seq)."""
        prev = GENESIS
        for r in self.audit_rows():
            expect = _row_hash(prev, r["ts"], r["client_id"], r["tool"], r["args"], r["outcome"], r["detail"])
            if r["prev_hash"] != prev or r["hash"] != expect:
                return False, r["seq"]
            prev = r["hash"]
        return True, None
