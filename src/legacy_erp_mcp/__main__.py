"""Run the MCP server: `legacy-erp-mcp --transport stdio|http`."""

from __future__ import annotations

import argparse
import asyncio
import sys


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="legacy-erp-mcp", description="MCP server for the fictional legacy ERP."
    )
    ap.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument(
        "--baseline", action="store_true", help="run the naive pass-through server (for comparison)"
    )
    args = ap.parse_args(argv)

    from .config import Settings

    settings = Settings.from_env()
    if args.baseline:
        from .baseline import build_baseline

        server = build_baseline(settings)
    else:
        from .server import build_server, build_services

        server = build_server(build_services(settings))

    if args.transport == "stdio":
        asyncio.run(server.run_stdio_async())
        return

    if not settings.auth_tokens and not args.baseline:
        sys.exit("refusing to serve HTTP without MCP_AUTH_TOKENS (run scripts/gen_dev_token.py)")
    import uvicorn

    from .auth import BearerAuthMiddleware

    app = server.streamable_http_app(host=args.host)
    if not args.baseline:
        app = BearerAuthMiddleware(app, settings.auth_tokens)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
