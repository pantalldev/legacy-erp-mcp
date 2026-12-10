"""HTTP front of the fictional ERP (stdlib only).

* `POST /erp/ws`   the SOAP-style endpoint the MCP server integrates with.
* `/admin/*`       test controls for the simulation (faults, reset, stats). These are not
                   part of the "legacy system"; they exist so tests and evals can flip
                   fault modes. The server binds to 127.0.0.1 only.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import batch, soap
from .core import ErpCore, ErpFault, FaultConfig

ERROR_PAGE = (
    b"<html><head><title>500 Internal Server Error</title></head><body>"
    b"<h1>Internal Server Error</h1><p>ERPWEB01: unexpected condition. Contact MIS.</p></body></html>"
)


class _Handler(BaseHTTPRequestHandler):
    server: _ErpHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # keep test output quiet
        if self.server.verbose:
            super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj, default=str).encode(), "application/json")

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_GET(self) -> None:
        core = self.server.core
        if self.path == "/admin/faults":
            return self._json(200, core.faults.to_dict())
        if self.path == "/admin/stats":
            return self._json(200, {**core.stats, "orders": core.count_orders()})
        if self.path == "/admin/ground-truth":
            return self._json(200, core.ground_truth())
        if self.path == "/health":
            return self._json(200, {"ok": True})
        self._send(404, b"not found", "text/plain")

    def do_POST(self) -> None:
        core = self.server.core
        body = self._body()
        if self.path == "/admin/faults":
            patch = json.loads(body or b"{}")
            with core.lock:
                if patch.pop("_clear", False):
                    core.faults = FaultConfig()
                for k, v in patch.items():
                    if not hasattr(core.faults, k):
                        return self._json(400, {"error": f"unknown fault {k}"})
                    setattr(core.faults, k, v)
            return self._json(200, core.faults.to_dict())
        if self.path == "/admin/reset":
            core.reset()
            return self._json(200, {"ok": True})
        if self.path == "/admin/batch":
            return self._json(200, {"written": batch.write_nightly(core, self.server.drop_dir)})
        if self.path != "/erp/ws":
            return self._send(404, b"not found", "text/plain")

        with core.lock:
            core.stats["requests"] += 1
            f = core.faults
            down = f.down
            latency = f.latency_ms
        if down:
            # endpoint is down: accept the TCP connection, then drop it with no response
            self.close_connection = True
            return
        if latency:
            time.sleep(latency / 1000)
        try:
            op, params = soap.parse_request(body)
        except ErpFault as e:
            return self._send(500, soap.fault(e.code, e.message), "text/xml; charset=ISO-8859-1")
        with core.lock:
            if f.fail_next > 0 and (not f.fail_ops or op in f.fail_ops):
                f.fail_next -= 1
                fail = True
            else:
                fail = False
        if fail:
            return self._send(500, ERROR_PAGE, "text/html")
        with core.lock:
            slow = f.slow_op == op and f.slow_count > 0
            if slow:
                f.slow_count -= 1
            phase, delay = f.slow_phase, f.slow_delay_s
        if slow and phase == "before":
            time.sleep(delay)  # the ERP is busy: the work commits late, after the caller gave up
        try:
            out = soap.dispatch(core, op, params)
            status = 200
        except ErpFault as e:
            out, status = soap.fault(e.code, e.message), 500
        if slow and phase == "after":
            time.sleep(delay)  # the work is already committed; only the reply is late
        self._send(status, out, "text/xml; charset=ISO-8859-1")


class _ErpHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, core: ErpCore, drop_dir: Path, verbose: bool = False):
        super().__init__(addr, _Handler)
        self.core = core
        self.drop_dir = drop_dir
        self.verbose = verbose

    def handle_error(self, request, client_address) -> None:
        # a caller that timed out and hung up is normal here; anything else is still printed
        import sys

        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


@dataclass
class ErpHandle:
    url: str
    core: ErpCore
    drop_dir: Path
    httpd: _ErpHTTPServer
    thread: threading.Thread

    @property
    def ws_url(self) -> str:
        return self.url + "/erp/ws"

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def make_server(
    host: str = "127.0.0.1",
    port: int = 0,
    db_path: str | Path = ":memory:",
    drop_dir: str | Path = "var/drop",
    verbose: bool = False,
) -> _ErpHTTPServer:
    core = ErpCore(db_path)
    drop = Path(drop_dir)
    httpd = _ErpHTTPServer((host, port), core, drop, verbose)
    batch.write_nightly(core, drop)
    return httpd


def start_in_thread(
    port: int = 0, db_path: str | Path = ":memory:", drop_dir: str | Path = "var/drop"
) -> ErpHandle:
    httpd = make_server(port=port, db_path=db_path, drop_dir=drop_dir)
    t = threading.Thread(target=httpd.serve_forever, name="fake-erp", daemon=True)
    t.start()
    host, real_port = httpd.server_address[:2]
    return ErpHandle(f"http://{host}:{real_port}", httpd.core, httpd.drop_dir, httpd, t)
