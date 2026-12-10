"""CLI for the fictional ERP: `legacy-erp serve`, `legacy-erp faults '{"down": true}'`."""

from __future__ import annotations

import argparse
import contextlib
import json
import urllib.request

from .server import make_server


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="legacy-erp", description="Fictional legacy ERP (synthetic data).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the ERP on 127.0.0.1")
    s.add_argument("--port", type=int, default=8070)
    s.add_argument("--db", default="var/erp/erp.sqlite")
    s.add_argument("--drop-dir", default="var/drop")
    s.add_argument("--verbose", action="store_true")
    f = sub.add_parser("faults", help="set fault modes on a running ERP, as JSON")
    f.add_argument("patch", nargs="?", default="{}")
    f.add_argument("--url", default="http://127.0.0.1:8070")
    args = ap.parse_args(argv)

    if args.cmd == "serve":
        httpd = make_server(port=args.port, db_path=args.db, drop_dir=args.drop_dir, verbose=args.verbose)
        print(
            f"fictional ERP listening on http://127.0.0.1:{httpd.server_address[1]}/erp/ws (synthetic data)",
            flush=True,
        )
        with contextlib.suppress(KeyboardInterrupt):
            httpd.serve_forever()
    else:
        req = urllib.request.Request(
            args.url + "/admin/faults",
            data=args.patch.encode(),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as r:
            print(json.dumps(json.load(r), indent=2))


if __name__ == "__main__":
    main()
