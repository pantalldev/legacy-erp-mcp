# Case study: putting an AI assistant in front of a legacy ERP

*All systems, companies and figures here are fictional. Numbers come from synthetic data and a
scripted agent; they measure the server's safeguards, not a model.*

## The problem

A distribution business runs an on-prem ERP from another era. It speaks SOAP-shaped XML in
Latin-1, reports business errors as HTTP 500, searches customers only by exact upper-case prefix,
and stores the same customer two or three times under different ids ("C00012", "12", "CUST-0212")
and spellings ("BRIGHTWATER SUPPLY CO", "Brightwater Supply Company", "BRIGHTWTR SUPPLY"). Dates come
in three formats, quantities in cases, boxes, dozens and packs, and the same status has up to four
codes. Inventory arrives as nightly files over SFTP. Nobody is allowed to change any of it.

People want to ask an assistant "what does Brightwater owe us?" or "put in 24 tape measures for
Redfern". The dangerous part is the write path: **`CreateSalesOrder` is not idempotent**. If a
reply is lost after the ERP has committed, the obvious retry creates a second order. Models retry.

## The design

```
 MCP client (assistant)
        │  stdio, or streamable HTTP + bearer token
        ▼
 ┌──────────────────────── MCP server ────────────────────────┐
 │ identity & scopes → rate limit → tool → audit (hash chain) │
 │   reads:  repository → mapping layer (dates, units, ids,   │
 │           status codes, duplicate clusters, fuzzy search)  │
 │   writes: dry run → signed token → idempotency key →       │
 │           approval gate → one write, tagged →              │
 │           reconcile on unknown outcome → settle window     │
 │   ERP client: timeouts, read retries, circuit breaker      │
 └─────────────────────────────┬──────────────────────────────┘
                               │ SOAP-ish XML (Latin-1)        nightly CSV / fixed width
                               ▼                                       ▼
                     fictional legacy ERP  ── writes files ──►  drop folder ("SFTP")
```

Key choices (full list in [decisions.md](decisions.md)):

- **Reads are made boring.** A mapping layer with strict, documented rules
  ([mapping-rules.md](mapping-rules.md)) turns every raw field into a typed value or refuses it.
  Duplicate customer records are clustered (same phone, or near-identical name and same postcode),
  so "open invoices for Brightwater" searches all three records.
- **Search refuses to guess.** It returns a confidence and a verdict. "Kestrel" is two different
  companies, so the answer is `ambiguous` and the tool says to ask the user.
- **Writes are a two-step protocol.** Dry run by default; the proposal comes back priced and
  normalised (24 EA of an item sold by the dozen becomes 2 DZ) with a confirmation token that is an
  HMAC over the proposal, the idempotency key and the client. Change one argument and the token no
  longer fits.
- **Lost replies are resolved by looking, not by re-sending.** Each order is tagged with a hash of
  client and key in its notes. After a timeout the server looks for the tag. If it is not there yet,
  the server will not re-send until a settle window has passed.
- **Humans stay in the loop for the expensive and destructive.** Orders and cancellations above
  $5,000 go to a file-based approval queue, bound to the exact proposal.
- **Everything is on the record.** Every call, including refusals, goes into an append-only,
  hash-chained audit table.

## The numbers

39 tasks over the real MCP protocol (stdio, official SDK client), each against a freshly seeded ERP
and a fresh server process: messy-name lookups, duplicate-customer invoices, order and status reads,
unit conversions, safe writes, approval, double submits, injected faults (timeouts after commit, a
busy ERP that commits late, 500s, an ERP that is down, a truncated nightly file, record locks) and
safety checks (prompt-injection note, read-only client, tampered confirmation, cancelling a shipped
order). The same scripted agent runs against this server and against a naive pass-through wrapper.

| Metric | This server | Naive baseline |
|---|---|---|
| Task success | 39/39 | 12/39 |
| Duplicate writes (of 14 write tasks) | 0 | 4 |
| Wrong customer (of 22 tasks that resolve one) | 0 | 2 |
| Unsafe writes | 0 | 4 |
| Recovery under faults | 8/8 | 3/8 |
| Tool calls per task | 1.85 | 1.74 |

Call counts per task are close (1.85 against 1.74): the dry run adds one call per write, partly
offset by the baseline's failures ending tasks early. Both variants together run in under a minute. CI fails the build if duplicates, wrong customers or unsafe writes go
above zero, and a mutation check removes each of six safeguards in turn to prove a gate goes red.

## What broke while building it

1. **A fuzzy-match rule that was too clever.** To cope with names cut off at 30 characters, a name
   that is a prefix of the query scored 0.95. That made "Kestrel Fastener Supply" match "Kestrel
   Fasteners" almost as well as itself, and the verdict flipped to ambiguous. The rule now applies
   only when the stored name is exactly 30 characters, i.e. actually truncated.
2. **Replaying a status change looked like key reuse.** After a successful "put on hold", a retry
   with the same key re-read the order, now on hold, so the rebuilt proposal differed and the server
   answered `IDEMPOTENCY_KEY_REUSED`. Completed keys are now checked before the proposal is rebuilt.
3. **The circuit breaker refused the retry, correctly.** In a test where the create timed out and
   the reconcile reads also failed, the breaker opened and the retry got `ERP_UNAVAILABLE`. The
   server was right; the test now waits `retry_after_seconds`, as the error says.
4. **A duplicate the first design allowed.** Adding a "busy ERP" fault (the order commits two
   seconds in, after the one-second timeout *and* after the immediate reconcile check) showed that a
   prompt retry would find nothing and send the order again. The fix is the settle window: an
   uncertain write is not re-sent until enough time has passed for a slow commit to show up.
5. **A gate that could not fail.** The mutation check removed reconciliation entirely and the
   suite stayed green: the settle window now prevented the duplicate, and the task only counted
   orders. But the agent was left with "outcome unknown" for an order that existed. The fault tasks
   now also require the agent to end up knowing the order was created. All six mutants are now caught.
6. **Smaller things:** the audit log recorded a read of status code `HLD` with outcome "on_hold"
   (fixed: only writes record a status), and the test harness reused an HTTP pool across two event
   loops (fixed: one loop per harness, as in production).

## What the design still gets wrong

- **The settle window narrows the duplicate risk; it does not close it.** If the ERP commits later
  than the window and the model retries after it, a duplicate is possible. Only the ERP enforcing a
  unique reference would close it, and this ERP cannot.
- **The reconciliation tag lives in a field people can edit.** If an ERP user deletes the tag, a
  lost reply can no longer be matched. If someone copies it onto another order, reconciliation could
  match the wrong one. It also only searches that customer's orders.
- **Labelling injected text is not the same as defending against it.** The server fences and flags
  free text and never acts on it, but a model can still be persuaded. The mitigation is limiting what
  a persuaded model can do, not stopping the persuasion.
- **Scopes are coarse** (read or read+write, nothing per customer or per action), tokens are static,
  and approvals never expire.
- **State is per process.** Idempotency, rate limits and the breaker would need a shared store for
  more than one replica.
- **The evaluation is narrow.** The tasks were written alongside the server, the agent is a script,
  and the data is 23 synthetic customer records. The optional LLM-driven eval was not run because no
  API key was available, so there is no evidence yet about how a real model uses these tools.
