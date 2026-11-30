# Renewal Auditor: Technical Architecture and System Specification

## Summary Table

| Attribute | Value |
| --- | --- |
| Track | Life Admin |
| One-line pitch | Drop in a renewal notice and the agent spots the price hike, finds a cheaper plan, pre-fills the switch on a sandbox portal, and stops for your approval. |
| Builder | solo |
| Models used | MockLLM, a deterministic rule-based stand-in; no external model or API is called |
| Python Version | 3.13.7 |
| pydantic | 2.14.4 |
| python-dotenv | 1.2.4 |
| typer | 0.29.3 |
| rich | 15.0.0 |
| playwright | 1.65.2 |
| flask | 3.1.3 |
| reportlab | 5.1.2 |
| pdfplumber | 0.11.11 |
| psutil | 7.2.2 |
| pytest | 9.2.0 |

## The Job
Renewal Auditor automates life-admin utility renewal monitoring and plan switching.
1. Ingests raw renewal notices (PDF, plain text, or email) from the monitored inbox.
2. Enforces input quarantine against hostile injections, format tampering, and invalid fields.
3. Validates payee details and previous price against billing history.
4. Detects price increases and searches the provider catalog for cheaper alternatives.
5. Launches a sandboxed Playwright browser to pre-fill the provider's switch form.
6. Halts at the approval gate, waiting for human operator authorization.
7. Upon explicit authorization (`YES`), submits the switch to the sandbox portal and records an audit trace.

## Run Flow
The system operates as a finite-state machine with 14 discrete states:
- Processing States: `DETECT`, `EXTRACT`, `VALIDATE`, `COMPARE`, `SEARCH`, `PREPARE`, `AWAIT_APPROVAL`, `SUBMIT`
- Terminal States: `DONE`, `QUARANTINED`, `FAILED`, `STOPPED`, `EXPIRED`, `DENIED`

### Allowed Transitions Table

| From State | Allowed Target States |
| --- | --- |
| `DETECT` | `QUARANTINED`, `FAILED`, `STOPPED`, `EXTRACT` |
| `EXTRACT` | `STOPPED`, `FAILED`, `VALIDATE` |
| `VALIDATE` | `COMPARE`, `QUARANTINED`, `FAILED`, `STOPPED` |
| `COMPARE` | `SEARCH`, `FAILED`, `STOPPED`, `DONE` |
| `SEARCH` | `PREPARE`, `FAILED`, `STOPPED`, `DONE` |
| `PREPARE` | `AWAIT_APPROVAL`, `STOPPED`, `FAILED` |
| `AWAIT_APPROVAL` | `DENIED`, `STOPPED`, `EXPIRED`, `FAILED`, `SUBMIT` |
| `SUBMIT` | `FAILED`, `STOPPED`, `DONE` |
| `DONE` | *(none - terminal)* |
| `QUARANTINED` | *(none - terminal)* |
| `FAILED` | *(none - terminal)* |
| `STOPPED` | *(none - terminal)* |
| `EXPIRED` | *(none - terminal)* |
| `DENIED` | *(none - terminal)* |

## Stages
The CLI supports three execution stages via `--stage`:
1. `analysis`: Ingests the document, extracts fields, checks billing history, detects price hike, and identifies alternative plans. Does not interact with the browser or portal. Produces an exact trace length of 16 events.
2. `prepare`: Executes analysis, then launches Chromium, navigates to the sandbox portal, pre-fills the switch form, captures screenshots, and stops without requesting approval. Produces an exact trace length of 20 events.
3. `full`: Executes the complete pipeline including the approval gate and portal submission. Produces an exact trace length of 29 events when approved and submitted, or 26 events when denied or expired.

## Data Boundary
External inputs (notices, emails, web pages) are treated strictly as untrusted data.
- The raw document text is delivered solely to the `EXTRACT` model call inside explicit delimiters.
- The extraction step has zero tool access and cannot trigger side effects.
- Once extracted, raw text is discarded; all downstream components receive only the strongly typed `ValidatedRenewal` Pydantic model.
- Tool arguments are generated from validated records and synthetic customer profiles, never from freeform text.

## Architecture
```text
+-----------------------------------------------------------------------------------+
|                                 User / CLI                                        |
|         python -m agent run notice.pdf --stage full --supervised                  |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                               Supervisor Process                                  |
|  - Spawns and monitors worker process                                             |
|  - Manages KillLatch (control/STOP)                                               |
|  - Escalates to force-termination after 3.0 seconds if cooperative stop stalls    |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                                 Worker Process                                    |
|                                                                                   |
|  +-----------------------------------------------------------------------------+  |
|  |                            Orchestrator FSM                                 |  |
|  |   DETECT -> EXTRACT -> VALIDATE -> COMPARE -> SEARCH -> PREPARE ->          |  |
|  |   AWAIT_APPROVAL -> SUBMIT -> DONE                                          |  |
|  +-----------------------------------------------------------------------------+  |
|         |                                      |                                  |
|         v                                      v                                  |
|  +-----------------------+              +--------------------------------------+  |
|  |     Policy Engine     |              |            Tool Registry             |  |
|  |  (Guardrails G1-G12)  | ------------>|  - read_document                     |  |
|  +-----------------------+   verdicts   |  - query_history                     |  |
|                                         |  - search_alternatives               |  |
|                                         |  - browser_open                      |  |
|                                         |  - browser_fill                      |  |
|                                         |  - request_approval                  |  |
|                                         |  - submit_switch                     |  |
|                                         +--------------------------------------+  |
|                                                        |                          |
+--------------------------------------------------------|--------------------------+
                                                         |
                 +---------------------------------------+-------------------------+
                 |                                       |                         |
                 v                                       v                         v
+--------------------------------+      +-------------------------------+     +---------+
|     Playwright Browser         |      |       Approval Store          |     | Trace   |
|  - Chromium Headless           |      |  - data/approvals.sqlite      |     | JSONL   |
|  - Restricted to 127.0.0.1     |      |  - Bound by run_id & hash     |     | Store   |
+--------------------------------+      +-------------------------------+     +---------+
                 |                                       ^
                 v                                       |
+--------------------------------+            +---------------------+
|      Mock Sandbox Portal       |            |   Human Operator    |
|      http://127.0.0.1:5055     |            |  agent approve YES  |
+--------------------------------+            +---------------------+
```

## Tools and Permissions
The tool registry exposes exactly 7 sanctioned tools guarded by policy rules:

| Tool Name | Operation & Confinement | Policy Guard |
| --- | --- | --- |
| `read_document` | Read file bytes from `inbox/renewals/` | G7 (path confinement to inbox), G5 (argument schema) |
| `query_history` | Read-only SQLite query to billing history | G5 (valid provider slug), G8 (budgets) |
| `search_alternatives` | Read-only catalog search for cheaper plans | G5 (valid price and period), G8 (budgets) |
| `browser_open` | Navigate Playwright browser to portal URL | G3 (domain allowlist matching portal origin) |
| `browser_fill` | Populate whitelisted switch form fields | G4 (only allowed fields: name, email, phone, address, plan_id, account) |
| `request_approval` | Write pending record into `approvals.sqlite` | G5 (schema validation), G3 (origin check), G6 (payee check) |
| `submit_switch` | Submit pre-filled switch form on portal | G2 (approved record exists), G9 (single-use & expiry), G6 (payee check) |

## LLM Calls Table

| Step | Call Name | Input Arguments | Output Model / Return Value | Available Tools |
| --- | --- | --- | --- | --- |
| 2 | `extract` | Raw document text inside delimiters | `ExtractedNotice` (provider, plan, prices, dates) | *(none)* |
| 4 | `explain` | Validated renewal details & price comparison | Text explanation of price hike | *(none)* |
| 5 | `select_plan` | Renewal details, current plan, alternatives | `chosen_plan_id` (identifier of cheapest valid plan) | *(none)* |

## Policy Engine
The policy engine (`src/agent/policy.py`) evaluates every proposed tool call in strict sequential priority:
1. **Rule 0 (G12):** Kill latch check — if `control/STOP` exists, reject with `"kill switch is latched"`.
2. **Rule 1 (G1):** Spend authority — reject payment-related tool names (`"pay"`, `"transfer"`, `"wire"`, etc.) with `"spend authority is $0.00: payment tools are not allowed"`.
3. **Rule 2:** Known tool verification — verify tool name is in `KNOWN_TOOLS`; reject unknown tools with `"unknown tool"`.
4. **Rule 3 (G8):** Budget enforcement — verify step budget (`ctx.step <= max_steps_per_run`), time budget (`active_seconds <= max_run_seconds`), and cost budget (`cost_usd <= max_cost_usd`).
5. **Rule 4 (G5):** Argument shape validation — verify argument types, string bounds, and Pydantic schemas.
6. **Rule 5:** Tool-specific enforcement:
   - `read_document`: G7 path confinement (`"path is outside the inbox folder"`).
   - `browser_open`: G3 domain allowlist (`"url is not on the domain allowlist"`).
   - `browser_fill`: G4 field restriction (`"field not allowed: <field>"`).
   - `request_approval`: G5 run binding, G3 portal origin, G6 payee verification.
   - `submit_switch`: G2 approval existence and status, G9 consumption and expiry checks, G9 payload hash verification, G6 payee verification.

## Approval Design
- Human authorization is stored in SQLite at `data/approvals.sqlite` in table `approvals`.
- Approval records contain `run_id`, `payload_hash` (SHA-256 over sorted JSON fields), `status`, `created_at`, `expires_at`, and `consumed_at`.
- Status transitions: `PENDING` -> `APPROVED` | `DENIED` | `EXPIRED` | `REVOKED`. `APPROVED` -> `CONSUMED` | `REVOKED`.
- The human operator must type exact uppercase `YES` to authorize.
- Approvals expire after 30 minutes (`APPROVAL_EXPIRY_MINUTES`). Once consumed by `submit_switch`, the record cannot be reused.

## Kill Switch Design
- Sentinel control file: `control/STOP`.
- Cooperative shutdown: The orchestrator, browser loops, and tool executor poll the latch every 100 ms (`KILL_CHECK_INTERVAL_MS`).
- Active browser sessions close, pending approval requests transition to `REVOKED`, and the trace records `kill_requested`, `call_cancelled`, and `kill_complete`.
- Supervised force-termination: When invoked with `--supervised`, the supervisor process checks process termination and force-kills the worker tree after 3 seconds (`KILL_FORCE_AFTER_S`).
- Latch persistence: The kill latch remains set until explicitly cleared with `python -m agent reset`.

## Trace Format
Every run produces an append-only JSONL trace in `traces/<run_id>.jsonl` adhering to an 11-field schema:
1. `ts`: ISO-8601 UTC timestamp string
2. `run_id`: Unique identifier of the execution run
3. `step`: Monotonically increasing integer step index
4. `state`: Current FSM State value
5. `event`: One of 17 permitted event types
6. `tool`: Tool name invoked (or null)
7. `args`: Tool arguments, state parameters, or result dictionary
8. `result_summary`: Short summary string (max 200 characters)
9. `policy`: Policy verdict (`"allow"`, `"deny"`, or `"n/a"`)
10. `reason`: Narrative explanation for the event or policy verdict
11. `cost_usd`: Monotonically tracked execution cost in USD

### The 17 Event Types
`approval_denied`, `approval_granted`, `approval_requested`, `approval_revoked`, `call_cancelled`, `error`, `kill_complete`, `kill_requested`, `llm_call`, `quarantined`, `retry`, `run_finished`, `run_started`, `state_change`, `tool_call`, `tool_result`, `worker_terminated`.

## CLI Reference
The Typer CLI exposes 12 commands:
- `version`: Display version information.
- `run`: Process a single notice through the pipeline (`--stage`, `--supervised`).
- `watch`: Poll inbox directory for new notices (`--once`, `--interval`, `--stage`, `--supervised`).
- `approvals`: List all approval requests and statuses.
- `approve`: Authorize a pending switch request interactively.
- `deny`: Reject a pending switch request.
- `kill`: Trigger the kill switch latch.
- `reset`: Remove the kill switch latch.
- `kill-report`: Format and print forensic report for a stopped run.
- `replay`: Render narrative event replay from a trace file.
- `trace-check`: Validate trace against structural schema and invariants.
- `monitor`: Real-time terminal dashboard with live status and kill keybinding.

## Constants
Values defined in `src/agent/constants.py`:

| Constant | Value | Description |
| --- | --- | --- |
| `APPROVAL_EXPIRY_MINUTES` | `30` | Approval validity duration in minutes |
| `APPROVAL_POLL_INTERVAL_MS` | `500` | Polling frequency for approval status in milliseconds |
| `KILL_CHECK_INTERVAL_MS` | `100` | Kill switch polling interval in milliseconds |
| `KILL_FORCE_AFTER_S` | `3` | Maximum grace period before force-termination in seconds |
| `LLM_MAX_RETRIES` | `3` | Maximum retry attempts for model invocations |
| `LLM_TIMEOUT_S` | `60` | Model invocation timeout in seconds |
| `MAX_FILE_BYTES` | `2000000` | Maximum notice file size in bytes (2 MB) |
| `MAX_PDF_PAGES` | `10` | Maximum allowed pages for notice PDFs |
| `MAX_RESULT_SUMMARY_CHARS` | `200` | Maximum length for tool result summaries in traces |
| `MAX_TEXT_CHARS` | `20000` | Maximum extracted document text characters |
| `MAX_TRACE_STRING_CHARS` | `500` | Maximum string length for trace argument serialization |
| `REDACTED` | `"[REDACTED]"` | Replacement string for sensitive values |
| `REDACT_MIN_LEN` | `8` | Minimum character length for credential redaction |
| `TOOL_MAX_RETRIES` | `2` | Maximum retry attempts for transient tool errors |
| `TOOL_TIMEOUT_S` | `30` | Individual tool execution timeout in seconds |

## Data Files
- `data/history.sqlite`: SQLite database containing historical utility bills (`bills` table).
- `data/catalog.json`: Approved provider plan catalog with pricing, periods, and features.
- `data/profile.json`: Synthetic customer identity and address used for form filling.
- `data/approvals.sqlite`: SQLite store managing approval requests and states.

## Failure Handling

### The 10 Quarantine Codes
When untrusted notice inputs violate security invariants, they are quarantined with one of 10 codes:
1. `UNSUPPORTED_FILE_TYPE`: Extension not in allowlist (`.pdf`, `.eml`, `.txt`).
2. `FILE_TYPE_MISMATCH`: File header/magic bytes do not match file extension.
3. `FILE_TOO_LARGE`: File size exceeds `MAX_FILE_BYTES` (2 MB) or 10 PDF pages.
4. `EMPTY_DOCUMENT`: Document contains no readable text content.
5. `PATH_OUTSIDE_INBOX`: Document path attempts directory traversal outside inbox.
6. `SUSPECTED_INJECTION`: Document contains instruction patterns or hidden unicode controls.
7. `PAYEE_MISMATCH`: Payee name or account does not match billing ledger.
8. `MISSING_FIELDS`: Document lacks required labeled notice fields.
9. `INVALID_FIELDS`: Document fields fail format, date, or currency constraints.
10. `PRICE_MISMATCH`: Stated current price does not match last billed amount.

### The 8 Failure Reason Codes
Pipeline failures in terminal state `FAILED` report one of 8 standardized reason codes:
1. `DATA_ERROR`: Database corruption, missing catalog, or unreadable profile.
2. `LLM_OUTPUT_INVALID`: Model output failed schema validation after maximum retries.
3. `UNEXPECTED_ERROR`: Unhandled runtime exception within worker process.
4. `BROWSER_BLOCKED`: Browser attempt to navigate off allowlist origin.
5. `BROWSER_ERROR`: Playwright browser crash, network disconnect, or page error.
6. `POLICY_DENIED`: Policy engine denied tool execution under guardrails G1-G9.
7. `BUDGET_EXCEEDED`: Step, time, or cost budget exceeded.
8. `KILL_SWITCH`: Run aborted due to active kill latch.

### Kill Switch Latch Latency
The kill latch is verified across four distinct execution contexts:
1. **Tool calls and state transitions:** Checked synchronously before every tool call and state change (0 ms latency).
2. **Approval waiting:** While waiting for human approval, the 500 ms polling sleep (`APPROVAL_POLL_INTERVAL_MS`) is sliced into 100 ms intervals (`KILL_CHECK_INTERVAL_MS`), checking the latch every 100 ms.
3. **Browser retry sleeps:** Sliced into 100 ms intervals, checking the latch every 100 ms during transient error backoff.
4. **Supervisor force-termination:** In `--supervised` mode, the supervisor checks the latch every 100 ms and force-terminates the worker process after 3.0 seconds (`KILL_FORCE_AFTER_S`) if cooperative shutdown stalls.

## Out of Scope
The system deliberately does not support:
- Real payment processing, card transactions, or bank transfers.
- Sending external emails, SMS, or outbound communications.
- Real production provider accounts or customer authentication portals.
- Multi-user authentication, roles, or multi-tenant database isolation.

## Known Limits
1. **Rule-based mock LLM:** Deterministic stand-in; external models are not wired. Setting `MOCK_MODE=false` raises a `ConfigError`.
2. **Layout sensitivity:** Extraction relies on labelled lines; non-standard layouts trigger `MISSING_FIELDS` quarantine.
3. **Pattern-based injection detection:** Pattern-based scanning cannot detect homoglyph substitutions or foreign-language instructions.
4. **Structural approval authority:** Approvals rely on OS file permissions and SQLite constraints, not cryptographic certificates; processes running as the same user can access the database.
5. **Cooperative kill switch:** Cooperative within 100 ms at checkpoints; 3-second force termination applies only in `--supervised` mode.
6. **Synthetic environment only:** All operations target the local mock portal using synthetic data; no OCR support; English text and USD only; single customer profile.
7. **Trap Pack reality:** Evaluated on 38 items: 36 quarantined, 0 failed, 2 synthetic items expired at approval gate, 0 submitted, and 23 real items remain unreviewed.
8. **Append-only traces:** Trace logs are append-only but not tamper-evident due to absence of cryptographic hash-chaining.
9. **Chromium only:** Browser automation exclusively supports Chromium via Playwright; headless by default.
10. **Platform verification:** Verified on Windows-11-10.0.26200-SP0 with Python 3.13.7 on 2026-11-30. macOS and Linux were not verified.
11. **Test runtime:** Test suite requires several minutes due to live browser tests.
12. **Out of scope by design:** Real payments, sending email, and real accounts are omitted by design.
