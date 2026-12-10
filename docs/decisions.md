# Decisions

Built unattended in one session. Where a call had to be made, the conservative option was taken and
written down here.

| # | Decision | Why | Cost |
|---|---|---|---|
| 1 | Build the ERP in-repo (stdlib HTTP server, SQLite) and treat it as unchangeable | The integration problems need a system you cannot fix; stdlib keeps it dependency-free | It is a model of a legacy system, not a real one |
| 2 | SOAP-style XML by hand, not a SOAP library | No WSDL tooling needed; the client shows the parsing that real integrations need | Not WSDL-complete |
| 3 | Simulate SFTP with a local folder and atomic rename | Runbook rule: no third-party services. Stated plainly in code and README | No SSH, no partial-transfer semantics of real SFTP |
| 4 | Official `mcp` Python SDK, version 2.3 (`MCPServer`) | Required by the runbook; it was the version pip installed | SDK 2.x APIs differ from the many 1.x examples online |
| 5 | Tools return `CallToolResult` with `structured_content` and `is_error` | Errors reach the model as data with a code, `retryable` and a hint, per the MCP spec's tool-error guidance | Slightly more boilerplate per tool |
| 6 | Writes are dry run **by default** | A model that forgets the flag gets a proposal, not a write | One extra call per write |
| 7 | Confirmation token = HMAC over (proposal hash, idempotency key, client), 10-minute expiry, stateless | Binds the confirmation to the exact change; nothing to store | Key rotation invalidates outstanding tokens (acceptable) |
| 8 | Idempotency keys scoped per client, stored in SQLite | A key is a client's promise; two clients cannot collide | Single-process store (see limits) |
| 9 | Each order carries a tag `[mcp:<hash of client+key>]` in the ERP notes field | The only free field long enough; `CUST_PO` is the customer's and CHAR(20) | Uses 21 of 200 note characters; visible to ERP users |
| 10 | A lost reply is reconciled by looking for the tag, never re-sent blindly | Timeouts after commit are the classic duplicate source | One extra read per uncertain write |
| 11 | Settle window (10 s default) before an uncertain write may be re-sent | The mutation check plus a "busy ERP" fault showed that a commit can land after the first reconcile check | Slower recovery; still a window, not a guarantee |
| 12 | Same order under a new key within 24 h is refused unless `allow_duplicate=true` | Models lose keys; the second identical order is almost always a mistake | A genuine repeat order needs one explicit flag |
| 13 | Approval threshold $5,000, file-based queue, approval bound to the proposal hash | Simple and auditable; approving one change cannot unlock another | No notifications; a human must run the CLI |
| 14 | Cancellations count their order value against the threshold; holds and releases do not | Cancelling is the destructive action | Holds are not gated |
| 15 | Only open, on-hold and backordered orders can change status | The ERP itself accepts anything; shipped and closed orders must not be cancelled from chat | A real ops team may need more transitions |
| 16 | Reads retry with exponential backoff, no jitter; writes never auto-retry | Reproducible tests; write retries are the reconciliation path | Many clients would want jitter |
| 17 | Circuit breaker: 3 consecutive transient failures, 15 s open, one probe | Stop hammering a down ERP; tell the model when to come back | Thresholds untuned against a real system |
| 18 | Business faults (SOAP Fault) count as "ERP is up" for the breaker | A record lock is not an outage | — |
| 19 | Inventory falls back to the newest *complete* nightly file (header, every row, trailer count) and is marked `stale` with `as_of` | Better a labelled old number than none; a short file must never be trusted | Can be a day old |
| 20 | Bearer tokens from `MCP_AUTH_TOKENS` with `read` / `read+write` scopes; placeholders and short tokens refused at start-up; HTTP refuses to start without tokens | Least privilege, no accounts needed | No OAuth or rotation |
| 21 | stdio identity defaults to **read-only** | Conservative: writes must be switched on deliberately | One env var to set for local write use |
| 22 | Rate limit: token bucket, 120 requests/minute per client | Protects the fragile ERP from one runaway agent | In memory, per process |
| 23 | Audit log: SQLite table, UPDATE/DELETE blocked by triggers, SHA-256 hash chain, every call including refusals; tokens shortened in the log | Tamper-evident without extra infrastructure | Someone with file access can still drop the triggers; the chain detects edits but not truncation of the tail |
| 24 | Free text returned inside `{untrusted_text, warning, mentioned_orders, flags}` | The server cannot stop a model obeying text, but it can label it and never act on it itself | Flags are a regex heuristic |
| 25 | Evals use a scripted agent over stdio, no LLM | Deterministic, free, runs in CI; the runbook allowed an LLM eval only with an existing key, and none was set | Measures the server's safeguards, not a model's judgement |
| 26 | Baseline has the same tool names but no safeguards, and no `dry_run` parameter | Fair comparison: the same agent adapts to what each server offers | The baseline's weaknesses are by construction; it is a reference point, not a straw man of any real product |
| 27 | Gates: zero duplicates, zero wrong customers, zero unsafe writes, success >= 0.95, recovery >= 0.85; baseline must show duplicates > 0 | Hard safety lines at zero; the baseline gate proves the suite can see duplicates at all | Thresholds set after the first run |
| 28 | Mutation check removes six guards one at a time and requires a red gate for each | Tests that the gates can fail, Harbor & Pine style | Adds about 15 s to CI |
| 29 | Commit trailer `Co-Authored-By: Claude Sonnet 5.5` | Specified verbatim by the runbook | The session that wrote the code ran on a different Claude model; noted in the hand-over |
