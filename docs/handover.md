# Hand-over: Legacy ERP over MCP (portfolio project 2)

Built unattended on 2026-12-10 from `RUNBOOK.md`. Repo: `pantalldev/legacy-erp-mcp` (**private**).

## What was built
- **Fictional legacy ERP** (`erp/`): SOAP-style XML endpoint (Latin-1, faults as HTTP 500), seeded
  messy data (23 customer records for 18 companies, duplicates, CHAR(30) names, three date formats,
  mixed units, several codes per status, free-text notes including a prompt-injection note), nightly
  inventory CSV and fixed-width price list in a local drop folder that simulates SFTP (atomic rename),
  and switchable faults: latency, HTML 500s, endpoint down, slow reply after commit, slow commit,
  record locks, truncated nightly file. `CreateSalesOrder` is deliberately not idempotent.
- **MCP server** (`src/legacy_erp_mcp/`, official `mcp` SDK 2.3, stdio and streamable HTTP): 5 read
  tools and 2 write tools. Writes: dry run by default, HMAC confirmation token bound to the change,
  key and client, idempotency keys in SQLite, reconciliation of lost replies by an ERP-side tag, a
  settle window before any re-send, a same-order-new-key guard, a $5,000 approval threshold with a
  file queue and `legacy-erp-approve` CLI, allowed-transition checks, and an append-only, hash-chained
  audit log. Bearer auth with read / read+write scopes, per-client rate limit, read retries with
  backoff, timeouts, circuit breaker, structured errors.
- **Mapping layer** with documented rules (`docs/mapping-rules.md`) and unit tests.
- **Evals**: 39 scripted tasks over stdio with the SDK client, no LLM; naive pass-through baseline;
  quality gates in CI; mutation check that removes 6 guards one at a time.
- **Docs**: README, case study, decisions, threat model, mapping rules, demo transcript, eval report.

## What passed
- `ruff check` and `ruff format --check`: clean.
- `pytest`: 119 passed locally (macOS, Python 3.13.2).
- Evals (synthetic, scripted agent): this server 39/39, 0 duplicate writes, 0 wrong customers,
  0 unsafe writes, 8/8 fault recovery. Baseline 12/39, 4/14 duplicate writes, 2/22 wrong customers,
  4 unsafe writes, 3/8 recovery. All gates pass.
- Mutation check: all 6 mutants caught (each turns a gate red).
- GitHub Actions: green for every pushed commit through the eval commit (lint, tests, evals, gates,
  mutation check, report artifact). See the final section for the last commit's run.
- README quickstart checked by hand on spare ports: ERP served, `.env` generated (mode 600, ignored
  by git), HTTP server returned 401 without a token and answered a tool call with one, `legacy-erp
  faults` worked.

## Failures, gaps and unverified items
- **Optional LLM-driven eval: not run.** `ANTHROPIC_API_KEY` was not set, and the runbook forbids
  creating keys. No evidence yet about how a real model uses the tools.
- **100% on the safe server reflects coverage of designed-for failures**, not general quality. The
  tasks were written alongside the server.
- **Known residual risk:** a commit that lands after the 10 s settle window, followed by a retry after
  the window, could still duplicate. The reconciliation tag sits in an ERP notes field that people can
  edit.
- **Single process** state (idempotency, rate limit, breaker). Static bearer tokens; no rotation.
- Not tested on Windows; CI runs on Ubuntu, local runs on macOS.
- The MCP server was exercised by the SDK client (stdio, in-process and HTTP), **not** by a desktop
  MCP client app such as Claude Desktop.
- **Commit trailer:** every commit ends with `Co-Authored-By: Claude Sonnet 5.5`, exactly as the
  runbook specified. The session that wrote the code ran on Claude Opus 5.5; change the trailer
  wording in future runbooks if you want it to match.
- **`RUNBOOK.md` is in the first commit's history** (`97ad92f`). It was untracked later and is now
  gitignored, but it is still visible in history. It contains your build instructions, local paths and
  project names. If you make the repo public, decide whether to rewrite history first (not done: it
  would need a force-push).
- A local `.env` with a random dev token now exists in the project folder (gitignored, mode 600). It
  was created by the quickstart check; delete it if you do not want it.

## Next steps
1. Run an LLM-driven eval once you have a key: same tasks, the model chooses the calls; measure
   whether it honours `verdict`, `untrusted_text` and the dry run.
2. Add a demo recording (asciinema) from `scripts/demo.py`.
3. Decide on the history question above, then make the repo public (command below).
4. Ideas: per-tool scopes, approval expiry, a shared state store, jitter on backoff.

## Make the repository public (your call)
```bash
gh repo edit pantalldev/legacy-erp-mcp --visibility public --accept-visibility-change-consequences
```

## Final CI status
Recorded at the end of the run in the short hand-over note (`legacy-erp-mcp-handover.md`).
