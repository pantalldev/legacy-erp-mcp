"""Create a local .env with a random dev bearer token and signing key.

The values are written to .env (gitignored) and never printed. Run once:
    python scripts/gen_dev_token.py
Read the token from .env when you configure your MCP client.
"""

from __future__ import annotations

import secrets
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    env = ROOT / ".env"
    if env.exists() and "--force" not in sys.argv:
        sys.exit(".env already exists; pass --force to replace its token and key")
    shutil.copy(ROOT / ".env.example", env)
    text = env.read_text()
    text = text.replace("dev-agent:read+write:CHANGE_ME", f"dev-agent:read+write:{secrets.token_urlsafe(32)}")
    text = text.replace("MCP_SIGNING_KEY=CHANGE_ME", f"MCP_SIGNING_KEY={secrets.token_hex(32)}")
    env.write_text(text)
    env.chmod(0o600)
    print(f"wrote {env} (mode 600) with a new dev token and signing key; the values are not printed")


if __name__ == "__main__":
    main()
