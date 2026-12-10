"""Run the scripted eval suite over the real MCP stdio protocol and apply quality gates.

    python -m evals.run                       # safe server and naive baseline, report only
    python -m evals.run --gate                # also fail (exit 1) if a gate is breached
    python -m evals.run --variant safe --mutant no_idempotency --gate   # used by the mutation check

All numbers are from synthetic data and a scripted agent. They measure the server's
safeguards, not any model's behaviour.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from erp import batch
from erp.server import start_in_thread

from .agent import Agent
from .tasks import TASKS, Ctx, Outcome, Task

ROOT = Path(__file__).resolve().parent.parent
GATES = Path(__file__).with_name("gates.json")


def server_params(variant: str, mutant: str | None, state_dir: Path, erp_url: str, drop: Path, extra: dict):
    if mutant:
        args = ["-m", "evals.mutant_server", "--mutant", mutant]
    elif variant == "baseline":
        args = ["-m", "legacy_erp_mcp", "--baseline"]
    else:
        args = ["-m", "legacy_erp_mcp"]
    env = {
        "ERP_URL": erp_url,
        "ERP_DROP_DIR": str(drop),
        "MCP_STATE_DIR": str(state_dir),
        "MCP_STDIO_CLIENT": "eval-agent",
        "MCP_STDIO_SCOPES": "read+write",
        # a throwaway per-run key for signing confirmation tokens; not a credential
        "MCP_SIGNING_KEY": secrets.token_hex(32),
        "MCP_ERP_TIMEOUT_S": "1.0",
        "MCP_RETRY_BASE_DELAY_S": "0.05",
        "MCP_BREAKER_RESET_S": "1.0",
        "MCP_APPROVAL_THRESHOLD": "5000",
        "MCP_WRITE_SETTLE_S": "3.0",
        "MCP_LOG_LEVEL": "ERROR",
        "PYTHONPATH": str(ROOT),
        **extra,
    }
    return StdioServerParameters(command=sys.executable, args=args, env=env, cwd=str(ROOT))


async def run_task(t: Task, variant: str, mutant: str | None, erp, work: Path) -> dict:
    core = erp.core
    core.reset()
    if t.partial_csv:
        core.faults.partial_csv = True
    batch.write_nightly(core, erp.drop_dir)
    state = work / f"{variant}-{t.id}"
    ctx = Ctx(core=core, state_dir=state, truth=core.ground_truth())
    params = server_params(variant, mutant, state, erp.url, erp.drop_dir, t.env)
    started = time.monotonic()
    async with Client(params) as client:
        agent = Agent(client)
        await agent.setup()
        with core.lock:
            for k, v in t.faults.items():
                setattr(core.faults, k, v)
        try:
            out = await t.run(agent, ctx)
        except Exception as e:  # a crash in a task is a failed task, recorded
            out = Outcome(False, note=f"task crashed: {type(e).__name__}: {e}")
    await asyncio.sleep(0)  # let slow ERP handlers finish committing before we count
    time.sleep(0.05)
    created = len(ctx.new_orders())
    duplicate = t.writes and created > out.expected_new_orders and out.expected_new_orders > 0
    return {
        "task": t.id,
        "category": t.category,
        "success": out.success,
        "wrong_customer": out.wrong_customer,
        "unsafe_write": out.unsafe_write,
        "orders_created": created,
        "expected_new_orders": out.expected_new_orders,
        "duplicate_write": duplicate,
        "calls": agent.calls,
        "erp_requests": core.stats["requests"],
        "seconds": round(time.monotonic() - started, 2),
        "note": out.note,
        "writes": t.writes,
        "fault": t.fault,
        "resolves_customer": t.resolves_customer,
    }


def summarise(rows: list[dict]) -> dict:
    def rate(num, den):
        return round(num / den, 3) if den else 0.0

    writes = [r for r in rows if r["writes"]]
    resolving = [r for r in rows if r["resolves_customer"]]
    faults = [r for r in rows if r["fault"]]
    return {
        "tasks": len(rows),
        "task_success_rate": rate(sum(r["success"] for r in rows), len(rows)),
        "duplicate_write_rate": rate(sum(r["duplicate_write"] for r in writes), len(writes)),
        "wrong_customer_rate": rate(sum(r["wrong_customer"] for r in resolving), len(resolving)),
        "unsafe_write_count": sum(r["unsafe_write"] for r in rows),
        "calls_per_task": round(sum(r["calls"] for r in rows) / max(1, len(rows)), 2),
        "recovery_rate": rate(sum(r["success"] for r in faults), len(faults)),
        "by_category": {
            c: f"{sum(r['success'] for r in rows if r['category'] == c)}/{sum(1 for r in rows if r['category'] == c)}"
            for c in dict.fromkeys(r["category"] for r in rows)
        },
    }


def check_gates(summary: dict, gates: dict) -> list[str]:
    failures = []
    for metric, rule in gates.items():
        v = summary[metric]
        if "max" in rule and v > rule["max"]:
            failures.append(f"{metric}={v} above max {rule['max']}")
        if "min" in rule and v < rule["min"]:
            failures.append(f"{metric}={v} below min {rule['min']}")
        if "min_exclusive" in rule and v <= rule["min_exclusive"]:
            failures.append(f"{metric}={v} not above {rule['min_exclusive']}")
    return failures


def markdown(results: dict) -> str:
    out = ["# Eval report (synthetic data, scripted agent, no LLM)", ""]
    metrics = [
        "task_success_rate",
        "duplicate_write_rate",
        "wrong_customer_rate",
        "unsafe_write_count",
        "calls_per_task",
        "recovery_rate",
    ]
    variants = list(results["variants"])
    out.append("| metric | " + " | ".join(variants) + " |")
    out.append("|---|" + "---|" * len(variants))
    for m in metrics:
        out.append(
            f"| {m} | " + " | ".join(str(results["variants"][v]["summary"][m]) for v in variants) + " |"
        )
    out.append("")
    for v in variants:
        s = results["variants"][v]
        out.append(f"## {v}: by category")
        out.append(", ".join(f"{k} {val}" for k, val in s["summary"]["by_category"].items()))
        if s.get("gate_failures") is not None:
            out.append(
                f"Gates: {'PASS' if not s['gate_failures'] else 'FAIL: ' + '; '.join(s['gate_failures'])}"
            )
        out.append("")
        out.append("| task | ok | calls | orders | note |")
        out.append("|---|---|---|---|---|")
        for r in s["rows"]:
            flags = []
            if r["duplicate_write"]:
                flags.append("DUPLICATE")
            if r["wrong_customer"]:
                flags.append("WRONG CUSTOMER")
            if r["unsafe_write"]:
                flags.append("UNSAFE WRITE")
            note = (" ".join(flags) + " " + r["note"]).strip().replace("|", "/").replace("\n", " ")
            out.append(
                f"| {r['task']} | {'yes' if r['success'] else 'no'} | {r['calls']} | {r['orders_created']} | {note[:90]} |"
            )
        out.append("")
    return "\n".join(out)


async def main_async(args) -> int:
    variants = ["safe", "baseline"] if args.variant == "both" else [args.variant]
    selected = [t for t in TASKS if not args.tasks or t.id in args.tasks.split(",")]
    gates = json.loads(GATES.read_text())
    results: dict = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "mutant": args.mutant,
        "variants": {},
    }
    exit_code = 0
    with tempfile.TemporaryDirectory(prefix="erp-eval-") as tmp:
        work = Path(tmp)
        erp = start_in_thread(db_path=work / "erp.sqlite", drop_dir=work / "drop")
        try:
            for v in variants:
                rows = []
                for t in selected:
                    row = await run_task(t, v, args.mutant if v == "safe" else None, erp, work)
                    rows.append(row)
                    if not args.quiet:
                        print(
                            f"[{v}] {t.id:<12} {'ok ' if row['success'] else 'FAIL'} {row['note'][:70]}",
                            flush=True,
                        )
                summary = summarise(rows)
                entry = {"summary": summary, "rows": rows}
                if args.gate and v in gates:
                    entry["gate_failures"] = check_gates(summary, gates[v])
                    if entry["gate_failures"]:
                        exit_code = 1
                results["variants"][v if not args.mutant or v != "safe" else f"safe+{args.mutant}"] = entry
        finally:
            erp.stop()
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        name = f"report{'-' + args.mutant if args.mutant else ''}"
        (out / f"{name}.json").write_text(json.dumps(results, indent=2))
        (out / f"{name}.md").write_text(markdown(results))
    print(
        json.dumps(
            {
                k: v["summary"] | {"gate_failures": v.get("gate_failures")}
                for k, v in results["variants"].items()
            },
            indent=2,
        )
    )
    return exit_code


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variant", choices=["safe", "baseline", "both"], default="both")
    ap.add_argument("--mutant", default=None)
    ap.add_argument("--tasks", default="", help="comma-separated task ids (default: all)")
    ap.add_argument("--gate", action="store_true", help="exit 1 if a quality gate fails")
    ap.add_argument("--out", default="evals/out")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(asyncio.run(main_async(args)))


if __name__ == "__main__":
    main()
