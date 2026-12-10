"""Async client for the legacy ERP's SOAP-style endpoint.

* Reads are retried with exponential backoff on transient failures (timeouts, dropped
  connections, the HTML 500 page). Business faults (SOAP Faults) are never retried here.
* Writes are sent exactly once. A write that times out has an UNKNOWN outcome (the ERP may
  have committed it); the safety layer resolves that by reconciliation, never by blind retry.
* A circuit breaker stops calling the ERP after repeated transient failures.
"""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import httpx

from erp.soap import build_request

from .resilience import CircuitBreaker, backoff_delays


@dataclass
class ErpError(Exception):
    kind: str  # "timeout" | "unavailable" | "circuit_open" | "fault" | "protocol"
    message: str
    fault_code: str = ""
    retry_after_s: float | None = None

    def __str__(self) -> str:
        return f"{self.kind}: {self.message}"

    @property
    def transient(self) -> bool:
        return self.kind in ("timeout", "unavailable")


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _parse(content: bytes, status: int) -> ET.Element:
    """Return the operation's payload element, or raise ErpError."""
    ctype_is_xml = content.lstrip().startswith(b"<?xml") or content.lstrip().startswith(b"<soap")
    if not ctype_is_xml:
        raise ErpError("unavailable", f"ERP returned HTTP {status} with a non-SOAP body")
    try:
        root = ET.fromstring(content)  # honours the ISO-8859-1 declaration
    except ET.ParseError as e:
        raise ErpError("protocol", f"unparseable ERP response: {e}") from e
    body = next((c for c in root if _local(c.tag) == "Body"), None)
    if body is None or len(body) == 0:
        raise ErpError("protocol", "ERP response has no SOAP body")
    first = body[0]
    if _local(first.tag) == "Fault":
        code = next((e.text for e in first.iter() if _local(e.tag) == "ErrorCode"), "") or ""
        msg = (first.findtext("faultstring") or "").strip()
        raise ErpError("fault", msg, fault_code=code)
    if status != 200:
        raise ErpError("unavailable", f"ERP returned HTTP {status}")
    return first[0] if len(first) else first


def rows(el: ET.Element) -> list[dict]:
    """Flatten <X><ROW><COL>v</COL>...</ROW></X> into dicts (nested lists for child groups)."""
    return [record(r) for r in el]


def record(el: ET.Element) -> dict:
    out: dict = {}
    for child in el:
        if len(child):
            out[child.tag] = [record(c) for c in child]
        else:
            out[child.tag] = child.text or ""
    return out


class ErpClient:
    def __init__(
        self,
        ws_url: str,
        timeout_s: float = 5.0,
        retry_attempts: int = 3,
        retry_base_delay_s: float = 0.2,
        breaker: CircuitBreaker | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.ws_url = ws_url
        self.timeout_s = timeout_s
        self.retry_attempts = max(1, retry_attempts)
        self.retry_base_delay_s = retry_base_delay_s
        self.breaker = breaker or CircuitBreaker()
        self._http = httpx.AsyncClient(timeout=timeout_s, transport=transport)
        self.calls = 0  # HTTP requests actually sent

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _send_once(self, op: str, params: dict) -> ET.Element:
        if not self.breaker.allow():
            raise ErpError(
                "circuit_open",
                "ERP marked unavailable after repeated failures; not calling it",
                retry_after_s=self.breaker.retry_after(),
            )
        self.calls += 1
        try:
            r = await self._http.post(
                self.ws_url,
                content=build_request(op, params),
                headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f"urn:legacy-erp:v1#{op}"},
            )
        except httpx.TimeoutException as e:
            self.breaker.record_failure()
            raise ErpError("timeout", f"ERP did not answer {op} within {self.timeout_s}s") from e
        except httpx.TransportError as e:
            self.breaker.record_failure()
            raise ErpError("unavailable", f"could not reach ERP for {op}: {type(e).__name__}") from e
        try:
            el = _parse(r.content, r.status_code)
        except ErpError as e:
            if e.transient:
                self.breaker.record_failure()
            else:
                self.breaker.record_success()  # a business fault means the ERP is up
            raise
        self.breaker.record_success()
        return el

    async def read(self, op: str, **params) -> ET.Element:
        delays = backoff_delays(self.retry_attempts, self.retry_base_delay_s)
        for attempt in range(self.retry_attempts):
            try:
                return await self._send_once(op, params)
            except ErpError as e:
                if not e.transient or attempt == self.retry_attempts - 1:
                    raise
                await asyncio.sleep(delays[attempt])
        raise AssertionError("unreachable")  # pragma: no cover

    async def write(self, op: str, **params) -> ET.Element:
        return await self._send_once(op, params)
