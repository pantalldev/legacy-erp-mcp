# Legacy ERP over MCP

An MCP server that lets an AI assistant read from and write to an old, awkward, on-prem ERP **safely**.
The ERP is part of this repo too, because the interesting problems only show up against a system you
are not allowed to change.

> **Everything here is fictional.** The ERP, its companies, people, items, orders and invoices are
> invented and generated from a fixed seed. No employer data, no real customers, nothing proprietary.
> Every number in this README comes from that synthetic data and a scripted test agent.

## What it shows

| Problem in the legacy system | What the MCP layer does |
|---|---|
| SOAP-style XML API, Latin-1 responses, faults as HTTP 500 | Typed client that tells a business fault from an outage |
| The same customer keyed in 2-3 times under different ids and spellings | Clusters duplicates (same phone, or near-identical name plus same postcode); searches all of a customer's records |
| Exact upper-case prefix search only | Fuzzy search with a confidence score and a verdict: `confident`, `ambiguous`, `weak`, `no_match` |
| Three date formats, mixed units (CS12, BX50, DZ, PK3), money as `1,234.5` | A documented, unit-tested mapping layer ([rules](docs/mapping-rules.md)) |
| `CreateSalesOrder` is **not idempotent**: resubmitting creates a duplicate | Dry run by default, signed confirmation token bound to the exact change, idempotency keys, reconciliation after a lost reply, a settle window before any re-send |
| Big or destructive changes go straight in | Orders and cancellations above a value threshold wait in a human approval queue |
| Status codes `O`, `OP`, `OPEN`, `10` all mean "open" | One mapping, and a tool that explains any code |
| Free-text notes typed by users | Returned fenced as `untrusted_text`, with instruction-like text flagged |
| Slow, flaky, sometimes down | Retries with backoff (reads only), timeouts, a circuit breaker, nightly-file fallback marked stale |
| Nothing records who did what | Append-only, hash-chained audit log of every tool call, including refused ones |

Plus bearer-token auth with per-client scopes for the HTTP transport, and per-client rate limits.

## 60-second quickstart

Needs Python 3.12+. No Docker, no API keys.

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest                      # unit and integration tests
python -m evals.run         # the eval suite: safe server vs naive baseline (about a minute)
python scripts/demo.py      # a short transcript: lookup, safe write, timeout, retry
```

To run it for an MCP client:

```bash
legacy-erp serve &                       # the fictional ERP on 127.0.0.1:8070
python scripts/gen_dev_token.py          # writes .env (gitignored) with a random token; prints no secrets
set -a && . ./.env && set +a
legacy-erp-mcp --transport http          # streamable HTTP on 127.0.0.1:8080/mcp, bearer auth required
# or: MCP_STDIO_SCOPES=read+write legacy-erp-mcp --transport stdio
legacy-erp-approve list                  # see writes waiting for a human
legacy-erp faults '{"down": true}'       # break the ERP on purpose
```

## Tools

| Tool | Kind | Notes |
|---|---|---|
| `search_customers` | read | fuzzy, de-duplicated, with confidence and verdict |
| `get_order` | read | accepts `SO-100023`, `100023`, `so#100023`; notes fenced as untrusted |
| `list_open_invoices` | read | across every duplicate record of the customer |
| `check_inventory` | read | converted to the unit you ask for; falls back to the last complete nightly file when the ERP is down |
| `explain_status_code` | read | any legacy order or invoice code |
| `create_sales_order` | write | dry run, confirm with token, idempotency key, approval above threshold |
| `update_order_status` | write | hold, release, cancel; checks allowed transitions; big cancellations need approval |

Errors are structured: `{"code", "message", "retryable", "retry_after_seconds", "hint"}`.

## Results (synthetic)

39 scripted tasks, each run against a fresh seeded ERP and a fresh MCP server process over **stdio,
using the official MCP Python SDK client**. The "agent" is a deterministic script that behaves like a
careful tool-using model (it dry-runs when the tool offers it, retries errors that look transient).
No LLM is involved, so the run is free and repeatable. Full report: [docs/results/eval-report.md](docs/results/eval-report.md).

| Metric | This server | Naive pass-through baseline |
|---|---|---|
| Task success | **39/39 (100%)** | 12/39 (31%) |
| Duplicate-write rate (write tasks) | **0/14** | 4/14 (29%) |
| Wrong-customer rate (tasks that resolve a customer) | **0/22** | 2/22 (9%) |
| Unsafe writes (unapproved, unauthorised, invalid, or not what was confirmed) | **0** | 4 |
| Recovery under injected faults | **8/8** | 3/8 |
| Tool calls per task | 1.85 | 1.74 |

The baseline is the same ERP behind a thin wrapper with the same tool names and no safeguards
([src/legacy_erp_mcp/baseline.py](src/legacy_erp_mcp/baseline.py)). Where it fails: it guesses between
two different "Kestrel" companies, misses invoices filed under a duplicate customer record, reports
inventory in the wrong unit, creates duplicate orders when a reply times out or a request is sent
twice, cancels a shipped order, writes a $5,960 order with no approval, and lets a read-only client write.

**Quality gates** ([evals/gates.json](evals/gates.json)) run in CI and fail the build if duplicate
writes, wrong-customer picks or unsafe writes go above zero, or success or recovery drop. A
**mutation check** ([evals/mutation_check.py](evals/mutation_check.py)) removes one safeguard at a time
(idempotency, reconciliation, de-duplication, approval, scope check, transition check) and confirms a
gate goes red for each. It caught a weak gate during development: see the case study.

## Honest limits

- **100% is a statement about coverage, not quality.** The tasks were written alongside the server, so
  they test the failure modes it was designed for. A real deployment would meet ones it was not.
- **No LLM was in the loop.** `ANTHROPIC_API_KEY` was not set when this was built, so the optional
  model-driven eval was not run. The scripted agent is more disciplined than a model; with a model you
  would also measure whether it reads `verdict`, honours `untrusted_text`, and shows the dry run.
- **Reconciliation has a window.** A lost reply is resolved by finding the order's tag in the ERP. If
  the ERP commits later than the settle window (10 s by default), a retry after the window could still
  duplicate. The real fix is a unique reference enforced by the ERP, which this ERP cannot do.
- **Single process.** Idempotency keys, rate limits and the circuit breaker live in one SQLite file and
  one process. Several replicas would need a shared store.
- **Fuzzy matching is tuned on 23 synthetic customer records.** Thresholds would need re-tuning on real data.
- **Auth is static bearer tokens** from an environment variable. No OAuth, no rotation, no mTLS.
- The ERP's SOAP is SOAP-shaped, not WSDL-complete. The SFTP exchange is simulated with a local folder.

More in [docs/case-study.md](docs/case-study.md), [docs/decisions.md](docs/decisions.md) and
[docs/threat-model.md](docs/threat-model.md). A sample session is in [docs/demo-transcript.txt](docs/demo-transcript.txt).

## Layout

```
erp/                 the fictional legacy ERP (treated as unchangeable)
  seed.py            seeded messy data and the ground truth used for scoring
  core.py soap.py    business logic and the SOAP-style envelope
  server.py batch.py HTTP endpoint, fault switches, nightly drop files
src/legacy_erp_mcp/
  server.py          MCP tools, identity, rate limit, audit, structured results
  actions.py         safe writes: dry run, token, idempotency, reconcile, approval
  repository.py      reads + mapping; untrusted text fencing; inventory fallback
  mapping.py         dates, money, units, ids, status codes, duplicates, fuzzy search
  erp_client.py      SOAP client, retries, circuit breaker
  store.py tokens.py approvals.py auth.py resilience.py csv_feed.py baseline.py
evals/               scripted agent, 39 tasks, runner, gates, mutants
tests/               pytest suite
docs/                case study, decisions, threat model, mapping rules, results, demo
```

## License

MIT. Synthetic data only.
