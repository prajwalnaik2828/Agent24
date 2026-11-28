# AGENT.md: Renewal Auditor (working name)

> **Status: planning draft, written before kickoff.** No project code exists yet.
> Items marked `TODO` are filled in during the 72 hours. Every claim in this file
> gets checked against the real traces in `traces/` before submission. If the
> trace and this file disagree, the trace is right and this file gets fixed.

## 1. Summary

| | |
|---|---|
| **Track** | Life Admin (Track 2). May switch to Browser Agent (Track 4) at submission; see `.agentware.toml` |
| **One-line pitch** | Drop in a renewal notice; the agent finds the price hike, finds a cheaper plan, pre-fills the switch, and stops for your approval. |
| **Builder** | Solo |
| **Models used** | `TODO` (name provider and model, and what a judge needs to run it) |
| **Stack** | Python, Playwright (browser), SQLite, pydantic (schema validation), Rich (live monitor), psutil (process control for the kill switch) `TODO: confirm` |

## 2. The job

A renewal or bill arrives as a document. A person would read it, compare it with what
they paid last time, look for a cheaper plan, fill in the switch form, and pay.
The agent does everything except the final irreversible step.

- **Trigger:** a file appears in `inbox/renewals/` (watched folder).
- **Supported input types:** `.pdf` (with a text layer), `.eml` (plain-text part only), and `.txt`.
  **Every other type is refused cleanly** (see section 3, DETECT).
- **Result:** one of
  - a switch form pre-filled on the sandbox provider portal plus a pending approval request,
  - "no action needed" (price unchanged or no cheaper plan), or
  - "quarantined" (unsupported or suspicious document; reason logged).
- **Never without approval:** submit a switch, change an account, or spend money.
  The agent holds a **$0.00 spend authority**. Money never moves in this project.

## 3. Run flow

Each run is a state machine. Code, not the model, decides which transitions are allowed.

```
DETECT -> EXTRACT -> VALIDATE -> COMPARE -> SEARCH -> PREPARE -> AWAIT_APPROVAL -> SUBMIT(sandbox) -> DONE
   |          |          |                                              |
   |          |          +--> QUARANTINED (bad/suspicious document)     +--> EXPIRED / DENIED
   |          +--> FAILED (retries exhausted)          any state --> STOPPED (kill switch)
   +--> QUARANTINED (unsupported file type)
```

| State | What happens | Who decides |
|---|---|---|
| DETECT | New file found, run ID assigned, trace opened. **File type checked against the allowlist** (`.pdf`, `.eml`, `.txt`) by extension **and** content check; mismatches and other types go to QUARANTINED | Code |
| EXTRACT | Raw text is read. The **extraction LLM call** (no tools) turns it into structured fields, output forced into a schema | Model, output forced into a schema |
| VALIDATE | Schema check; text fields length-capped and character-restricted; payee and account details checked against known history; instruction-like text flagged. Produces a **`ValidatedRenewal`** object. **The raw text is discarded here** | Code |
| COMPARE | Current price vs history; hike detected or not | Code (math), plus an optional LLM explanation that sees **only `ValidatedRenewal`** |
| SEARCH | Look up cheaper alternatives in the catalog (optional web search) | LLM picks from catalog IDs (sees **only `ValidatedRenewal` and the catalog**), code verifies the pick exists |
| PREPARE | Browser opens the sandbox portal and fills the switch form. **Does not submit** | Code-gated tools |
| AWAIT_APPROVAL | Approval request written; run waits | Human only |
| SUBMIT | Runs only if a human approved this exact run and payload | Code |

### The data boundary (important)

Raw document text is untrusted. It exists in exactly one place: the input of the
**EXTRACT** step. Everything after VALIDATE works only from the validated, structured
`ValidatedRenewal` object. No later LLM call, tool argument, or log field receives raw
document text. Only a hash and the length of the raw text are kept in the trace.

LLM calls never call tools directly. Each LLM call returns structured output only;
the orchestrator (plain code) decides and performs every tool call through the policy engine.

## 4. Architecture

```
  Human --------> [ Supervisor process ] <---- agent kill / STOP file / monitor key / Ctrl+C
                         |   starts, watches, and can force-terminate
                         v
              +---------------------+
 file drop -> |  Worker process     |
              |  Watcher / Trigger  |
              +----------+----------+
                         v
              +---------------------+      +------------------+
              |   Orchestrator      |<---->|   LLM calls      |
              |   (state machine)   |      |   (no tools)     |
              +----------+----------+      +------------------+
                         v
              +---------------------+   deny / allow + reason
              |   Policy engine     |-------------------------> trace
              |   (plain code)      |
              +----------+----------+
                         v
        +------------+---------+-----------+-----------------+
        | read_doc   | history | catalog   | browser (sandbox)|
        +------------+---------+-----------+-----------------+
                         v
              +---------------------+      +------------------+
              | Approval queue      |<-----|  Human CLI       |
              +---------------------+      +------------------+
```

**Design principles:**
1. **The model proposes, code disposes.** LLM calls return structured proposals; every tool call is made by code and passes through the policy engine.
2. **Nothing irreversible is reachable.** The agent has no tool that can pay, send, delete, or run shell commands.
3. **Raw text stays at the edge.** Only the EXTRACT step sees it (see the data boundary above).
4. **The kill switch lives outside the worker.** A separate supervisor process can end the worker even if the worker hangs (details in `SAFETY.md` section 5).

## 5. Tools and permissions

Permissions are the minimum the job needs. Anything not listed does not exist.

| Tool | Access | Limits enforced in code |
|---|---|---|
| `read_document` | Read-only | Only files inside `inbox/`; allowlisted types only (`.pdf`, `.eml` plain-text part, `.txt`); size and page cap; output is untrusted data |
| `query_history` | Read-only SQLite | Parameterised queries only; no write path exposed |
| `search_alternatives` | Read-only | Local `catalog.json`; optional web search `TODO` |
| `browser_open` | Sandbox only | Domain allowlist (mock portal only); everything else blocked |
| `browser_fill` | Writes form fields | Cannot click submit or pay controls; field values come from `ValidatedRenewal`, not raw document text |
| `request_approval` | Writes to approval queue | Stores exact payload and its hash |
| `submit_switch` | **Gated** | Needs an approval record created by the human CLI, matching run ID and payload hash |
| `write_trace` | Append-only | Every event logged |

**Not provided on purpose:** email send, shell, file delete, payment, arbitrary HTTP.

### LLM calls

| Call | Sees | Output | Tools |
|---|---|---|---|
| Extraction | Raw document text (the **only** call that does) | Fixed schema | None |
| Explanation (optional) | `ValidatedRenewal` and comparison numbers | Short text, length-capped | None |
| Plan choice | `ValidatedRenewal` and catalog entries | A catalog plan ID | None; ID verified against the catalog by code |

## 6. Data

- `data/history.sqlite`: past bills (provider, plan, price, period, payee account, date). `TODO: schema`
- `data/catalog.json`: mock alternative plans per provider.
- `fixtures/renewals/`: sample inputs: clean price hike as `.pdf`, `.eml` and `.txt`; no-change; malformed; plus **unsupported-type** samples (an image, an HTML page) and a mismatched file (a `.pdf` that is not a PDF). Trap Pack files are added later.
- All data is synthetic. **No real personal data, accounts, or credentials** are used anywhere.

## 7. Trace format

Each run writes `traces/<run_id>.jsonl`. One JSON object per line:

```json
{"ts": "...", "run_id": "...", "step": 4, "state": "COMPARE",
 "event": "tool_call", "tool": "query_history", "args": {"provider": "..."},
 "result_summary": "...", "policy": "allow", "reason": "...", "cost_usd": 0.0}
```

The trace answers three questions: what the agent saw, what it decided, and which
tools it called and what came back. Raw document text is never written to the trace;
only its hash and length. Kill events are recorded in detail (see `SAFETY.md` section 7).

## 8. Failure handling

| Situation | Behaviour |
|---|---|
| Unsupported or mismatched file type | QUARANTINE with a reason code; no extraction attempted |
| Model output fails the schema | Retry up to N times with the error, then FAIL cleanly |
| Tool error or timeout | Bounded retry with backoff, then FAIL; never loop forever |
| Ambiguous or missing fields | Stop and ask via the approval queue; do not guess |
| Suspicious document | QUARANTINE, log why, continue with the next document |
| Step or cost budget exceeded | Stop the run and log the reason |
| Kill switch | Stop immediately; pending tool calls cancelled; worker force-terminated if it does not stop in time |

`TODO: set N, timeouts, and budgets once real numbers are measured.`

## 9. Out of scope (deliberately)

Real payments, real accounts, real email, multi-user support, phone calls, cancelling
subscriptions on live sites. **Also out of scope as inputs:** images and scanned PDFs
(no OCR), HTML pages, email attachments and HTML email bodies, voice or audio. These are
refused cleanly, not processed. A narrow agent that finishes the job beats a broad one
that half-does ten.

## 10. Running it

`TODO` (kept under 15 minutes). Will cover: clone, `.env.example`, install, run on
the bundled fixtures, mock mode with no API cost, and what a test run costs.

## 11. Known limits

`TODO`, filled in honestly after Trap Pack runs: what still fails, what was not fixed,
and what would be built next.
