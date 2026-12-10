"""Retries with backoff, a circuit breaker and a per-client token-bucket rate limiter.

All take an injectable clock so tests do not sleep.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field

Clock = Callable[[], float]


def backoff_delays(attempts: int, base: float, cap: float = 5.0) -> list[float]:
    """Delays between attempts: base, 2*base, 4*base ... capped. No jitter, so runs are
    reproducible; with many clients you would add jitter (noted in docs/decisions.md)."""
    return [min(cap, base * (2**i)) for i in range(max(0, attempts - 1))]


@dataclass
class CircuitBreaker:
    """closed -> (N consecutive failures) -> open -> (reset_s later) -> half_open -> one probe.

    A probe success closes it; a probe failure re-opens it for another reset_s."""

    failure_threshold: int = 3
    reset_s: float = 15.0
    clock: Clock = time.monotonic
    failures: int = 0
    opened_at: float | None = None
    probing: bool = False

    @property
    def state(self) -> str:
        if self.opened_at is None:
            return "closed"
        if self.clock() - self.opened_at >= self.reset_s:
            return "half_open"
        return "open"

    def retry_after(self) -> float:
        if self.opened_at is None:
            return 0.0
        return max(0.0, self.reset_s - (self.clock() - self.opened_at))

    def allow(self) -> bool:
        st = self.state
        if st == "closed":
            return True
        if st == "half_open" and not self.probing:
            self.probing = True
            return True
        return False

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = None
        self.probing = False

    def record_failure(self) -> None:
        if self.probing or self.state == "half_open":
            self.opened_at = self.clock()
            self.probing = False
            return
        self.failures += 1
        if self.failures >= self.failure_threshold:
            self.opened_at = self.clock()


@dataclass
class RateLimiter:
    """Token bucket per client: `per_minute` tokens, refilled continuously."""

    per_minute: int
    clock: Clock = time.monotonic
    _buckets: dict[str, tuple[float, float]] = field(default_factory=dict)

    def check(self, client_id: str) -> float:
        """Take one token. Returns 0 if allowed, else seconds until a token is available."""
        now = self.clock()
        cap = float(self.per_minute)
        tokens, last = self._buckets.get(client_id, (cap, now))
        tokens = min(cap, tokens + (now - last) * cap / 60.0)
        if tokens >= 1.0:
            self._buckets[client_id] = (tokens - 1.0, now)
            return 0.0
        self._buckets[client_id] = (tokens, now)
        return (1.0 - tokens) * 60.0 / cap
