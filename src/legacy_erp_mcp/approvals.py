"""File-based human approval queue.

A write above the value threshold is not sent to the ERP. Instead a request file is written
to `<state>/approvals/pending/<id>.json`. A human approves or rejects it with the CLI
(`legacy-erp-approve approve <id> --by alice`), which moves it to `approved/` or `rejected/`.
The approval is bound to the exact proposal hash, so approving one change cannot unlock a
different one. The agent then repeats the same confirmed call and the write goes through.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path


class ApprovalQueue:
    def __init__(self, root: str | Path, clock=time.time):
        self.root = Path(root)
        self.clock = clock
        for sub in ("pending", "approved", "rejected"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def id_for(proposal_hash: str) -> str:
        return "apr-" + proposal_hash[:16]

    def status(self, proposal_hash: str) -> tuple[str, dict | None]:
        aid = self.id_for(proposal_hash)
        for st in ("approved", "rejected", "pending"):
            p = self.root / st / f"{aid}.json"
            if p.exists():
                rec = json.loads(p.read_text())
                if rec.get("proposal_hash") != proposal_hash:  # id collision: treat as unknown
                    return "none", None
                return st, rec
        return "none", None

    def submit(self, proposal_hash: str, proposal: dict, client_id: str, reason: str) -> str:
        aid = self.id_for(proposal_hash)
        rec = {
            "approval_id": aid,
            "proposal_hash": proposal_hash,
            "proposal": proposal,
            "requested_by": client_id,
            "reason": reason,
            "requested_at": self.clock(),
        }
        tmp = self.root / "pending" / f".{aid}.tmp"
        tmp.write_text(json.dumps(rec, indent=2, default=str))
        os.replace(tmp, self.root / "pending" / f"{aid}.json")
        return aid

    def decide(self, approval_id: str, approve: bool, by: str, note: str = "") -> dict:
        src = self.root / "pending" / f"{approval_id}.json"
        if not src.exists():
            raise FileNotFoundError(f"no pending approval {approval_id}")
        rec = json.loads(src.read_text())
        rec.update(
            {
                "decided_by": by,
                "decided_at": self.clock(),
                "decision_note": note,
                "decision": "approved" if approve else "rejected",
            }
        )
        dst = self.root / ("approved" if approve else "rejected") / f"{approval_id}.json"
        dst.write_text(json.dumps(rec, indent=2, default=str))
        src.unlink()
        return rec

    def pending(self) -> list[dict]:
        return [json.loads(p.read_text()) for p in sorted((self.root / "pending").glob("apr-*.json"))]


def cli(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(
        prog="legacy-erp-approve", description="Approve or reject queued ERP writes."
    )
    ap.add_argument("--state-dir", default=os.environ.get("MCP_STATE_DIR", "var/mcp"))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for name in ("approve", "reject"):
        p = sub.add_parser(name)
        p.add_argument("approval_id")
        p.add_argument("--by", required=True, help="who is deciding (recorded)")
        p.add_argument("--note", default="")
    args = ap.parse_args(argv)
    q = ApprovalQueue(Path(args.state_dir) / "approvals")
    if args.cmd == "list":
        for rec in q.pending():
            print(
                json.dumps(
                    {k: rec[k] for k in ("approval_id", "requested_by", "reason", "proposal")}, default=str
                )
            )
    else:
        rec = q.decide(args.approval_id, args.cmd == "approve", args.by, args.note)
        print(f"{rec['approval_id']}: {rec['decision']} by {rec['decided_by']}")
