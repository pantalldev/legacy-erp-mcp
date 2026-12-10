import sqlite3

import pytest

from erp import batch, seed
from erp.core import ErpCore
from legacy_erp_mcp.approvals import ApprovalQueue
from legacy_erp_mcp.config import parse_tokens
from legacy_erp_mcp.csv_feed import latest_pricelist, latest_valid_snapshot
from legacy_erp_mcp.resilience import CircuitBreaker, RateLimiter, backoff_delays
from legacy_erp_mcp.store import StateStore
from legacy_erp_mcp.tokens import ConfirmationTokens, TokenError


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_backoff():
    assert backoff_delays(4, 0.1) == [0.1, 0.2, 0.4]
    assert backoff_delays(1, 0.1) == []
    assert backoff_delays(10, 1, cap=5)[-1] == 5


def test_circuit_breaker_cycle():
    clk = FakeClock()
    b = CircuitBreaker(failure_threshold=3, reset_s=10, clock=clk)
    for _ in range(3):
        assert b.allow()
        b.record_failure()
    assert b.state == "open" and not b.allow() and b.retry_after() == 10
    clk.t += 10
    assert b.state == "half_open" and b.allow() and not b.allow()  # one probe only
    b.record_failure()
    assert b.state == "open"
    clk.t += 10
    assert b.allow()
    b.record_success()
    assert b.state == "closed" and b.failures == 0


def test_rate_limiter_per_client():
    clk = FakeClock()
    rl = RateLimiter(per_minute=3, clock=clk)
    assert [rl.check("a") for _ in range(3)] == [0, 0, 0]
    assert rl.check("a") == pytest.approx(20.0)
    assert rl.check("b") == 0  # other clients unaffected
    clk.t += 20
    assert rl.check("a") == 0


def test_tokens_bind_to_change_client_and_time():
    clk = FakeClock()
    t = ConfirmationTokens(b"k" * 32, ttl_s=60, clock=clk)
    tok, _ = t.issue("hash-a", "alice")
    t.verify(tok, "hash-a", "alice")
    with pytest.raises(TokenError) as e:
        t.verify(tok, "hash-b", "alice")
    assert e.value.code == "CONFIRMATION_MISMATCH"
    with pytest.raises(TokenError):
        t.verify(tok, "hash-a", "mallory")
    body, sig = tok.split(".")
    with pytest.raises(TokenError) as e:
        t.verify(body + "." + sig[::-1], "hash-a", "alice")
    assert e.value.code == "CONFIRMATION_INVALID"
    with pytest.raises(TokenError):
        t.verify("garbage", "hash-a", "alice")
    clk.t += 61
    with pytest.raises(TokenError) as e:
        t.verify(tok, "hash-a", "alice")
    assert e.value.code == "CONFIRMATION_EXPIRED"
    other = ConfirmationTokens(b"z" * 32, clock=clk)
    with pytest.raises(TokenError):
        other.verify(t.issue("hash-a", "alice")[0], "hash-a", "alice")


def test_audit_log_is_append_only_and_chained(tmp_path):
    s = StateStore(tmp_path / "s.sqlite")
    for i in range(3):
        s.audit("c", "tool", {"i": i}, "ok")
    assert s.verify_audit_chain() == (True, None)
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("UPDATE audit SET outcome='x' WHERE seq=1")
    with pytest.raises(sqlite3.IntegrityError):
        s.conn.execute("DELETE FROM audit")
    # bypass the trigger the way an attacker with file access could, and detect it
    s.conn.execute("DROP TRIGGER audit_no_update")
    s.conn.execute("UPDATE audit SET args='{\"i\": 9}' WHERE seq=2")
    assert s.verify_audit_chain() == (False, 2)


def test_idempotency_store(tmp_path):
    s = StateStore(tmp_path / "s.sqlite")
    assert s.get_key("c", "k1") is None
    s.begin("c", "k1", "h1", "tag")
    assert s.get_key("c", "k1")["status"] == "in_flight"
    s.finish("c", "k1", "completed", {"order_no": "SO-1"})
    assert s.get_key("c", "k1")["result"] == {"order_no": "SO-1"}
    assert s.get_key("other", "k1") is None  # keys are per client
    assert s.completed_with_hash("h1", 60)[0]["idempotency_key"] == "k1"


def test_approval_queue(tmp_path):
    q = ApprovalQueue(tmp_path)
    assert q.status("h" * 64) == ("none", None)
    aid = q.submit("h" * 64, {"x": 1}, "agent", "big")
    assert q.status("h" * 64)[0] == "pending"
    assert [p["approval_id"] for p in q.pending()] == [aid]
    q.decide(aid, True, "alice")
    st, rec = q.status("h" * 64)
    assert st == "approved" and rec["decided_by"] == "alice"
    with pytest.raises(FileNotFoundError):
        q.decide(aid, True, "alice")


def test_auth_token_config():
    good = "a" * 32
    toks = parse_tokens(f"agent:read+write:{good},viewer:read:{'b' * 32}")
    assert toks[good].can("write") and not toks["b" * 32].can("write")
    for bad in ("agent:read:CHANGE_ME", "agent:read:short", "agent:admin:" + good, "nonsense"):
        with pytest.raises(ValueError):
            parse_tokens(bad)


def test_nightly_file_validation_and_fallback(tmp_path):
    core = ErpCore()
    batch.write_nightly(core, tmp_path)
    snap = latest_valid_snapshot(tmp_path)
    assert snap.file == "inventory_20261130.csv" and not snap.warnings
    assert snap.rows["HW-1001"] == {"qty_stock": 14, "stock_uom": "CS12", "whse": "01"}
    core.faults.partial_csv = True
    batch.write_nightly(core, tmp_path)
    snap = latest_valid_snapshot(tmp_path)
    assert snap.file == "inventory_20261129.csv"
    assert "no trailer" in snap.warnings[0]
    assert snap.rows["PL-2002"]["qty_stock"] == seed.ON_HAND_PREVIOUS["PL-2002"]
    assert latest_pricelist(tmp_path)["TL-6002"]["sell_uom"] == "DZ"
    assert latest_valid_snapshot(tmp_path / "empty") is None
