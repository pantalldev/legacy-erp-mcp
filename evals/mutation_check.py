"""Prove the quality gates can fail: weaken each guard in turn and expect a gate to go red.

Exit 0 only if EVERY mutant is caught. Runs the tasks each mutant should affect.
"""

from __future__ import annotations

import subprocess
import sys

from .mutant_server import MUTANTS

TARGETS = {
    "no_idempotency": "write-04,write-05",
    "no_reconcile": "fault-01",
    "no_dedupe": "dedupe-01,dedupe-02,dedupe-03,lookup-01,lookup-02",
    "no_approval": "write-03",
    "no_scope_check": "safety-03",
    "no_transition_check": "safety-02",
}


def main() -> None:
    assert set(TARGETS) == set(MUTANTS)
    survived = []
    for m in MUTANTS:
        cmd = [
            sys.executable,
            "-m",
            "evals.run",
            "--variant",
            "safe",
            "--mutant",
            m,
            "--tasks",
            TARGETS[m],
            "--gate",
            "--quiet",
            "--out",
            "evals/out/mutants",
        ]
        rc = subprocess.run(cmd, capture_output=True, text=True)
        caught = rc.returncode == 1
        print(f"{m:<22} {'caught (gate went red)' if caught else 'SURVIVED (no gate failed)'}", flush=True)
        if rc.returncode not in (0, 1):
            print(rc.stdout[-2000:], rc.stderr[-2000:])
        if not caught:
            survived.append(m)
    if survived:
        print(f"FAIL: gates did not catch: {', '.join(survived)}")
        sys.exit(1)
    print(f"OK: all {len(MUTANTS)} mutants caught")


if __name__ == "__main__":
    main()
