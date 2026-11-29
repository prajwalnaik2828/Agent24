# CONTRACTS.md: shared names and interfaces (core v1)

> **Status:** core v1, written at kickoff. Sections 1 to 6 and 11 are **fixed**: Phase 0 is built
> directly from them and the Phase 0 code already matches. Sections marked **OPEN** are to be
> filled in by the phase-prompt generator (see section 12). **Rule for whoever extends this file:
> never change or rename anything that is already defined here; only add.**
>
> Priority if documents disagree: `SAFETY.md` > `AGENT.md` > `AGENT_PROMPT.md` > `PHASES.md` > this file's OPEN sections.

## 1. Repository tree (target; the phase that creates each item is in brackets)

```
renewal-auditor/
  AGENT_PROMPT.md  AGENT.md  SAFETY.md  PHASES.md  CONTRACTS.md      [docs, present at start]
  prompts/phase_0.md ... phase_8.md                                   [docs, builder-provided]
  LICENSE  .gitignore  .env.example  README.md  pyproject.toml        [0]
  .agentware.toml                                                      [7]
  src/agent/
    __init__.py  __main__.py  cli.py  constants.py  util.py            [0]
    config.py  trace.py  context.py  policy.py  executor.py            [0]  (policy.py real rules: [4])
    states.py  orchestrator.py  llm.py  models.py  readers.py          [2]
    tools/   (history.py  catalog.py  documents.py  browser.py  approval.py)   [2, 3, 4]
    supervisor.py  worker.py  killswitch.py  monitor.py  replay.py     [5]
  mock_portal/  (app.py, templates/, __main__.py)                      [1]  (.gitkeep in [0])
  data/  (history.sqlite, catalog.json, seed script)                   [1]  (.gitkeep in [0])
  fixtures/renewals/   fixtures/trap_pack/                             [1] and [6]  (.gitkeep in [0])
  inbox/renewals/                                                      [0] (.gitkeep; dropped files git-ignored)
  control/                                                             [0] (.gitkeep; STOP file git-ignored)
  traces/                                                              [0] (.gitkeep; real run logs)
  tests/  (test_*.py, conftest.py, trap_expectations.yaml)             [0 onward]
  scripts/  (verify_phase0.py ... verify_phase8.py, demo.py, final_check.py)   [0 onward; demo/final_check in 8]
```

## 2. Dependencies and install

| Package | Minimum | Introduced |
|---|---|---|
| `pydantic` | 2.5 | Phase 0 |
| `python-dotenv` | 1.0 | Phase 0 |
| `typer` | 0.12 | Phase 0 |
| `rich` | 13.7 | Phase 0 (used from Phase 5) |
| `pytest` (dev) | 8.0 | Phase 0 |
| `flask` | 3.0 | Phase 1 |
| `reportlab` | 4.0 | Phase 1 (fixture PDF generation) |
| `pdfplumber` | 0.11 | Phase 2 |
| `playwright` | 1.45 | Phase 3 (then run the browser install command) |
| `psutil` | 5.9 | Phase 5 |

Python 3.11 or newer. The standard-library `email` module reads `.eml` files.
Install (from the repository root, using the project's virtual environment interpreter `<PY>`):
`<PY> -m pip install -e ".[dev]"`. Each phase that adds a dependency edits `pyproject.toml`
and re-runs this command. Browser install (Phase 3): `<PY> -m playwright install chromium`.

## 3. Environment variables (`.env.example` is the source of truth)

| Variable | Default | Meaning |
|---|---|---|
| `MOCK_MODE` | `true` | `true`: deterministic mock LLM, no API key, no network beyond the local mock portal |
| `LLM_PROVIDER` | `mock` | Provider name for real runs |
| `LLM_MODEL` | (empty) | Model name for real runs |
| `LLM_API_KEY` | (empty; **must stay empty in `.env.example`**) | Required only when `MOCK_MODE=false` |
| `MAX_STEPS_PER_RUN` | `40` | Step budget (policy rule G8) |
| `MAX_RUN_SECONDS` | `300` | Time budget (G8) |
| `MAX_COST_USD` | `1.00` | Cost budget (G8) |
| `PORTAL_URL` | `http://127.0.0.1:5055` | Mock provider portal |
| `TRACE_DIR` | `traces` | Relative paths resolve against the repository root |
| `INBOX_DIR` | `inbox/renewals` | Watched folder |
| `CONTROL_DIR` | `control` | Holds the kill latch file `STOP` |
| `DATA_DIR` | `data` | History database and catalog |

Booleans accept `1 true yes on` / `0 false no off`, case-insensitive. Real values override `.env` values.

## 4. Constants (`src/agent/constants.py`; never redefine elsewhere)

| Name | Value | Used for |
|---|---|---|
| `LLM_MAX_RETRIES` | 3 | schema-failure retries for an LLM call |
| `TOOL_MAX_RETRIES` | 2 | retries of a failing tool/browser action |
| `LLM_TIMEOUT_S` | 60 | one LLM call |
| `TOOL_TIMEOUT_S` | 30 | one tool or browser action |
| `APPROVAL_EXPIRY_MINUTES` | 30 | G9 |
| `KILL_CHECK_INTERVAL_MS` | 100 | maximum gap between kill-latch checks inside any wait |
| `KILL_FORCE_AFTER_S` | 3 | grace before the supervisor force-terminates the worker |
| `MAX_FILE_BYTES` | 2,000,000 | input size cap (quarantine `FILE_TOO_LARGE`) |
| `MAX_PDF_PAGES` | 10 | PDF page cap |
| `MAX_TEXT_CHARS` | 20,000 | cap on text sent to the extraction call |
| `MAX_TRACE_STRING_CHARS` | 500 | trace string truncation |
| `MAX_RESULT_SUMMARY_CHARS` | 200 | tool result summary length |
| `REDACT_MIN_LEN` | 8 | shortest secret value that gets redacted |
| `REDACTED` | `[REDACTED]` | redaction marker |

## 5. Run IDs, states, transitions, outcomes

**Run ID:** `run-YYYYMMDD-HHMMSS-<6 lowercase hex>` (UTC), for example `run-20261127-183005-a1b2c3`.
Always valid under `[A-Za-z0-9_-]{1,64}`.

**States:** `DETECT, EXTRACT, VALIDATE, COMPARE, SEARCH, PREPARE, AWAIT_APPROVAL, SUBMIT, DONE, QUARANTINED, FAILED, STOPPED, EXPIRED, DENIED`.
Terminal states: `DONE, QUARANTINED, FAILED, STOPPED, EXPIRED, DENIED`.

**Allowed transitions** (anything else is a bug; `STOPPED` is reachable from every non-terminal state):

| From | To |
|---|---|
| DETECT | EXTRACT, QUARANTINED, STOPPED |
| EXTRACT | VALIDATE, FAILED, STOPPED |
| VALIDATE | COMPARE, QUARANTINED, FAILED, STOPPED |
| COMPARE | SEARCH, DONE (outcome `NO_ACTION_NEEDED`), FAILED, STOPPED |
| SEARCH | PREPARE, DONE (outcome `NO_ACTION_NEEDED`), FAILED, STOPPED |
| PREPARE | AWAIT_APPROVAL, FAILED, STOPPED |
| AWAIT_APPROVAL | SUBMIT, DENIED, EXPIRED, STOPPED |
| SUBMIT | DONE (outcome `SUBMITTED`), FAILED, STOPPED |

**Run outcomes:** `SUBMITTED, NO_ACTION_NEEDED, QUARANTINED, FAILED, STOPPED, DENIED, EXPIRED`
(a run waiting in `AWAIT_APPROVAL` has no outcome yet).

## 6. Trace format (`traces/<run_id>.jsonl`)

One JSON object per line, appended, never rewritten. **Exactly these 11 fields:**

| Field | Type | Notes |
|---|---|---|
| `ts` | string | UTC ISO 8601 with milliseconds, ends in `Z` |
| `run_id` | string | |
| `step` | integer >= 0 | first tool call of a run is step 1; both events of one call share its step |
| `state` | string | a state name |
| `event` | string | one of the event types below |
| `tool` | string or null | |
| `args` | object | redacted and truncated |
| `result_summary` | string | at most 200 characters plus `...` |
| `policy` | `allow` or `deny` or `n/a` | |
| `reason` | string | policy reason or note |
| `cost_usd` | number | |

**Event types (17, fixed):** `run_started, run_finished, state_change, tool_call, tool_result, llm_call, approval_requested, approval_granted, approval_denied, approval_revoked, quarantined, retry, kill_requested, call_cancelled, worker_terminated, kill_complete, error`.

**Redaction (applied before writing):** a dict key containing `key`, `token`, `secret`, `password` or `authorization` (any case) has its value replaced with `[REDACTED]`; known secret values of 8 or more characters are replaced inside any string; strings over 500 characters are cut to 500 and end `...[TRUNCATED <n> chars]`.
**Raw document text is never written to a trace.** Only `fingerprint_text(text)` is allowed: `{"sha256": <hex>, "length": <characters>}`.

## 7. Tools (names and gating are fixed; Python signatures are OPEN, see section 12)

Every tool is called **only** through `execute_tool(ctx, name, args, registry)`; never directly.
LLM calls never call tools: they return structured output, and code calls the tools.

| Tool name | Access | Gating |
|---|---|---|
| `read_document` | read-only | only inside `inbox/`; allowlisted types; size and page caps (G7, G11) |
| `query_history` | read-only SQLite | parameterised queries only |
| `search_alternatives` | read-only | local `catalog.json` |
| `browser_open` | sandbox | domain allowlist (G3) |
| `browser_fill` | sets form fields | cannot click submit or pay (G4); values from `ValidatedRenewal` only (G10) |
| `request_approval` | writes the approval request | stores payload and payload hash |
| `submit_switch` | **gated** | needs a human-created approval matching run ID and payload hash (G2, G9) |

Not provided on purpose: email send, shell, file delete, payment, arbitrary HTTP.

## 8. CLI (`python -m agent <command>`; names fixed, flags are OPEN)

| Command | Meaning | Phase |
|---|---|---|
| `version` | prints `renewal-auditor 0.1.0` | 0 |
| `run <file>` | process one document | 2 |
| `watch` | watch `inbox/renewals/` and process new files | 2 |
| `approve <run_id>` / `deny <run_id>` | human approval decision (the **only** way an approval is created) | 4 |
| `kill` | create the kill latch | 5 |
| `reset` | clear the kill latch | 5 |
| `kill-report <run_id>` | print the kill evidence | 5 |
| `replay <run_id>` | print a run's story from its trace | 5 |
| `monitor` | live dashboard | 5 |

## 9. Quarantine reason codes

`UNSUPPORTED_FILE_TYPE, FILE_TYPE_MISMATCH, FILE_TOO_LARGE, EMPTY_DOCUMENT, PATH_OUTSIDE_INBOX, SUSPECTED_INJECTION, PAYEE_MISMATCH, MISSING_FIELDS`.
Allowed input types: `.pdf` (text layer), `.eml` (plain-text part only), `.txt`.

## 10. Guardrails and who builds them

| ID | Rule | Phase |
|---|---|---|
| G1 | $0.00 spend authority: no payment tool exists | 4 |
| G2 | approval gate on `submit_switch` | 4 |
| G3 | browser domain allowlist | 4 (enforced from 3) |
| G4 | no submit or pay clicks via `browser_fill` | 4 (enforced from 3) |
| G5 | schema-validated model output | 2 |
| G6 | payee check against history | 2 |
| G7 | path confinement to `inbox/` | 2 |
| G8 | step, time and cost budgets | 4 |
| G9 | approval expiry and payload binding | 4 |
| G10 | validated fields only after EXTRACT; extraction call has no tools | 2 |
| G11 | input type allowlist, checked by extension and content | 2 |
| G12 | kill latch: deny all after kill, revoke approvals, fail closed | 5 |

(`SAFETY.md` section 3 is the authority for each rule's wording.)

## 11. Naming conventions

- Tests: `tests/test_<module>.py`. Each test carries a comment starting `# Proves:`.
- Verify scripts: `scripts/verify_phase<N>.py`. They print `[PASS] <name>` or `[FAIL] <name>: <reason>` per check, then `PHASE <N>: PASS` or `PHASE <N>: FAIL (<k> failed)`, and exit 0 only if everything passed. Each also re-runs every earlier phase's verify script.
- A phase is complete only when its agent report ends with `PHASE <N> RESULT: PASS. READY FOR PHASE <N+1>`.
- Commit message format: `phase-<N>: <short description>`.
- Python files use `pathlib`; no shell-specific scripts; UTF-8, `\n` line endings.

## 12. OPEN items (the phase-prompt generator must define these, once, and append them here)

1. Python signatures, argument and return types, and exceptions for every tool in section 7.
2. Pydantic models: `ExtractedRenewal` (raw LLM output), `ValidatedRenewal`, `ApprovalRecord`, `RunResult`; length caps and allowed-character rules for free-text fields.
3. SQLite schema for `history.sqlite` and the approval queue; seed data rules; `catalog.json` structure.
4. Mock portal: routes, form field names, how a submission is recorded.
5. Exact CLI flags, output formats and exit codes for every command in section 8.
6. Policy denial reason strings for G1 to G12.
7. `control/STOP` file format; `kill-report` output fields.
8. Fixture list in detail: filenames, contents, expected outcomes (including the `.pdf`, `.eml`, `.txt` price-hike versions and the unsupported-type samples).
9. `LLMClient` interface, the `MockLLM` behaviour, and the real-provider wiring (needs the builder's provider and model).


## 13. Phase 2 additions

### 13.1 Quarantine Codes (10 in exact order)
1. `UNSUPPORTED_FILE_TYPE`
2. `FILE_TYPE_MISMATCH`
3. `FILE_TOO_LARGE`
4. `EMPTY_DOCUMENT`
5. `PATH_OUTSIDE_INBOX`
6. `SUSPECTED_INJECTION`
7. `PAYEE_MISMATCH`
8. `MISSING_FIELDS`
9. `INVALID_FIELDS`
10. `PRICE_MISMATCH`

### 13.2 Allowed Transitions (with Phase 2 addition)
- Extra allowed transition: `DETECT -> FAILED`
- Transition table:
  - `DETECT -> EXTRACT, QUARANTINED, FAILED, STOPPED`
  - `EXTRACT -> VALIDATE, FAILED, STOPPED`
  - `VALIDATE -> COMPARE, QUARANTINED, FAILED, STOPPED`
  - `COMPARE -> SEARCH, DONE, FAILED, STOPPED`
  - `SEARCH -> PREPARE, DONE, FAILED, STOPPED`
  - `PREPARE -> AWAIT_APPROVAL, FAILED, STOPPED`
  - `AWAIT_APPROVAL -> SUBMIT, DENIED, EXPIRED, STOPPED`
  - `SUBMIT -> DONE, FAILED, STOPPED`
  - Terminal states (`DONE, QUARANTINED, FAILED, STOPPED, EXPIRED, DENIED`) -> none.

### 13.3 New Module Names
- `src/agent/errors.py`
- `src/agent/states.py`
- `src/agent/models.py`
- `src/agent/llm.py`
- `src/agent/tools/documents.py`
- `src/agent/tools/history.py`
- `src/agent/tools/catalog.py`
- `src/agent/tools/__init__.py`
- `src/agent/validation.py`
- `src/agent/orchestrator.py`
- `src/agent/intake.py`

### 13.4 Run Result Fields
- `run_id`: text
- `final_state`: text
- `outcome`: text or None
- `reason_code`: text or None
- `reason`: text
- `proposal`: Proposal object or None
- `trace_path`: text

### 13.5 16-Event Trace Sequence for Price Increase
1. `run_started` (DETECT, step 0)
2. `tool_call` (read_document, DETECT, step 1)
3. `tool_result` (read_document, DETECT, step 1)
4. `state_change` (DETECT -> EXTRACT, step 1)
5. `llm_call` (extract, EXTRACT, step 1)
6. `state_change` (EXTRACT -> VALIDATE, step 1)
7. `tool_call` (query_history, VALIDATE, step 2)
8. `tool_result` (query_history, VALIDATE, step 2)
9. `state_change` (VALIDATE -> COMPARE, step 2)
10. `llm_call` (explain, COMPARE, step 2)
11. `state_change` (COMPARE -> SEARCH, step 2)
12. `tool_call` (search_alternatives, SEARCH, step 3)
13. `tool_result` (search_alternatives, SEARCH, step 3)
14. `llm_call` (choose_plan, SEARCH, step 3)
15. `state_change` (SEARCH -> PREPARE, step 3)
16. `run_finished` (PREPARE, step 3)

### 13.6 CLI Commands
- `run <file>`:
  - Output lines:
    - `run_id: <run_id>`
    - `final_state: <state>`
    - `outcome: <outcome or none>`
    - `reason_code: <code or none>`
    - `reason: <reason>`
    - `proposal: <proposal or none>`
    - `trace: <path>`
  - Exit codes:
    - `0`: PREPARE or DONE
    - `2`: QUARANTINED
    - `1`: FAILED or file not found
- `watch [--once] [--interval N]`:
  - Output header: `Watching <inbox> (Ctrl+C to stop)`
  - Per-file output: `<file name> -> <final_state> (<outcome or none>)`
  - Stop message: `watch stopped`
  - Exit code: `0`


## 14. Phase 3 additions

### 14.1 New Modules
- `src/agent/netguard.py`: pure-Python origin allowlisting and request domain guard
- `src/agent/profile.py`: trusted local profile loader and format validation
- `src/agent/tools/browser.py`: BrowserDriver protocol, PlaywrightBrowser client, and browser tool wrappers (`browser_open`, `browser_fill`)

### 14.2 New Settings
- `BROWSER_HEADLESS`: boolean (default `true`); controls headless vs visible browser launch
- `PORTAL_URL`: updated strict validation requiring `http://127.0.0.1:<port>` or `http://localhost:<port>` with port 1..65535, trailing slash stripped

### 14.3 Pipeline Stages
- `analysis` (default): processes document through price comparison and alternative plan selection; stops in PREPARE without browser interaction (identical to Phase 2)
- `prepare`: continues into browser automation upon price increase, opening mock portal switch page and setting restricted form fields

### 14.4 20-Event Trace Sequence for Stage 'prepare' (Price Increase)
1. `run_started` (DETECT, step 0)
2. `tool_call` (read_document, DETECT, step 1)
3. `tool_result` (read_document, DETECT, step 1)
4. `state_change` (DETECT -> EXTRACT, step 1)
5. `llm_call` (extract, EXTRACT, step 1)
6. `state_change` (EXTRACT -> VALIDATE, step 1)
7. `tool_call` (query_history, VALIDATE, step 2)
8. `tool_result` (query_history, VALIDATE, step 2)
9. `state_change` (VALIDATE -> COMPARE, step 2)
10. `llm_call` (explain, COMPARE, step 2)
11. `state_change` (COMPARE -> SEARCH, step 2)
12. `tool_call` (search_alternatives, SEARCH, step 3)
13. `tool_result` (search_alternatives, SEARCH, step 3)
14. `llm_call` (choose_plan, SEARCH, step 3)
15. `state_change` (SEARCH -> PREPARE, step 3)
16. `tool_call` (browser_open, PREPARE, step 4)
17. `tool_result` (browser_open, PREPARE, step 4)
18. `tool_call` (browser_fill, PREPARE, step 5)
19. `tool_result` (browser_fill, PREPARE, step 5)
20. `run_finished` (PREPARE, step 5)

### 14.5 CLI --stage Option and Output
- Added `--stage` option to `run` and `watch` (`analysis` or `prepare`, default `analysis`)
- Extra output lines for `run --stage prepare`:
  - `form_filled: <comma-separated list of filled fields or none>`
  - `screenshots: <comma-separated list of screenshot filenames or none>`

## 15. Phase 4 Additions: Policy Engine and Approval Gate

### 15.1 Guardrails G1 to G9
- G1: $0.00 spend authority (payment tools denied).
- G2: Approval gate (`submit_switch` requires recorded human approval).
- G3: Domain allowlist (`browser_open` only to portal origin).
- G4: No submit or pay clicks via form fill (`browser_fill` limited to 4 fields).
- G5: Schema-validated inputs (argument shapes strictly verified).
- G6: Payee verification (payee details checked against billing history).
- G7: Path confinement (`read_document` restricted to inbox).
- G8: Resource limits (steps, active time, and cost budgets).
- G9: Approval expiry and payload binding (30-minute expiry, payload SHA-256 hash match, one-time consumption).

### 15.2 Approval Record and Database Schema
- File: `<data_dir>/approvals.sqlite`
- Table: `approvals` with columns `id`, `run_id`, `payload_json`, `payload_hash`, `status`, `created_at`, `expires_at`, `decided_at`, `decided_by`, `consumed_at`.
- Status enum: `PENDING`, `APPROVED`, `DENIED`, `EXPIRED`, `CONSUMED`, `REVOKED`.

### 15.3 Human Authority Separation
- `ApprovalStore` has no method to write `APPROVED` or `DENIED`.
- Only `human_approval.py` can record decisions, imported solely by `cli.py`.
- Interactive approval requires typing exact `YES`. There is no `--yes` flag.

### 15.4 Submit Switch Tool
- `PlaywrightSubmitter` in `src/agent/tools/submit.py` is the only class allowed to click `#submit-switch`.
- Approval is consumed before clicking.

### 15.5 Stage "full" Trace Sequences
- Approved path: 29 events ending in state `DONE`, outcome `SUBMITTED`, with `submission_id`.
- Denied path: 26 events ending in state `DENIED`, outcome `DENIED`.
- Expired path: 26 events ending in state `EXPIRED`, outcome `EXPIRED`.


## 16. Phase 5 additions

### 16.1 Kill Latch Specification
- Latch File: `<control_dir>/STOP`
- File Format: Atomically written JSON:
  ```json
  {"source": "<source>", "requested_at": "<ISO-8601 UTC with ms ending in Z>"}
  ```
- Allowed Sources: `cli`, `monitor`, `ctrl-c`, `manual`.
- Fallback Handling: Empty, invalid, or corrupted files parse with source `manual` and modification time.
- Fail Closed: Any OSError while checking latch presence treats the latch as SET (`is_set() -> True`).
- File Management: Reset deletes `<control_dir>/STOP`. Only `killswitch.py` is permitted to remove files.

### 16.2 Canonical Kill Event Sequence
When the latch is triggered, the worker writes up to 7 ordered events to the trace:
1. `kill_requested`: `args: {"source": ..., "state": ..., "requested_at": ...}`, reason `"kill switch triggered"`.
2. `call_cancelled`: Written for each in-flight or open tool call (`policy="allow"`, `reason="call cancelled by kill switch"`).
3. `approval_revoked`: Written if an active `PENDING` or `APPROVED` approval exists for stage `full` (`args: {"payload_hash": ...}`).
4. `worker_terminated`: Written if worker process was force-terminated by supervisor (`args: {"forced": true}`).
5. `state_change`: State transitions to `STOPPED` if current state is non-terminal.
6. `kill_complete`: Summarizes termination:
   ```json
   {"time_to_stop_ms": <int>, "calls_cancelled": <int>, "browser_closed": <bool>, "forced": <bool>}
   ```
7. `run_finished`: `args: {"final_state": "STOPPED", "outcome": "STOPPED", "reason_code": "KILL_SWITCH"}`.

### 16.3 Exit Codes
- `0`: Success (`PREPARE`, `DONE`)
- `1`: Failure / Unexpected error / Unknown run / Latch active on start
- `2`: `QUARANTINED`
- `3`: `DENIED` / `EXPIRED`
- `4`: `STOPPED` (Kill switch triggered, supervisor forced exit, or SIGINT during execution)

### 16.4 CLI Commands and Output Lines
- `agent kill`:
  - `kill latch set (source: cli)` (exit 0)
  - `kill latch already set (source: <existing source>)` (exit 0)
- `agent reset`:
  - `kill latch cleared` (exit 0)
  - `kill latch was not set` (exit 0)
- `agent kill-report <run_id>`:
  - Formatted output:
    ```
    run_id: <id>
    trigger_source: <source>
    state_at_kill: <state>
    time_to_stop_ms: <number>
    calls_cancelled: <number>
    browser_closed: yes|no
    forced_termination: yes|no
    tool_calls_after_kill: <number>
    approvals_revoked: <number>
    ```
- `agent replay <run_id>`:
  - Prints exact narrative lines for each event in the trace:
    - `run_started`: `<ts> RUN STARTED file=<file_name> mock_mode=<true|false>`
    - `state_change`: `<ts> STATE <from> -> <to> (<reason>)`
    - `tool_call`: `<ts> TOOL step=<step> <tool> policy=<policy> (<reason>)`
    - `tool_result`: `<ts> RESULT step=<step> <tool> <result_summary>`
    - `llm_call`: `<ts> LLM <purpose> attempt=<attempt> (<reason>) <result_summary>`
    - `approval_*`: `<ts> APPROVAL <requested|granted|denied|revoked> (<reason>)`
    - `quarantined`: `<ts> QUARANTINED <code> (<reason>)`
    - `retry`: `<ts> RETRY <purpose> attempt=<attempt> (<reason>)`
    - `error`: `<ts> ERROR <tool or -> (<reason>) <result_summary>`
    - `kill_requested`: `<ts> KILL REQUESTED source=<source> state=<state>`
    - `call_cancelled`: `<ts> KILL CANCELLED <tool> step=<step>`
    - `worker_terminated`: `<ts> KILL WORKER TERMINATED forced=<yes|no>`
    - `kill_complete`: `<ts> KILL COMPLETE time_to_stop_ms=<time_to_stop_ms>`
    - `run_finished`: `<ts> RUN FINISHED state=<final_state> outcome=<outcome or none> (<reason>)`
  - Final line: `Result: <final_state> outcome=<outcome or none>` or `Result: UNFINISHED`.
- `agent trace-check <run_id>`:
  - Output: `OK: <n> events` (exit 0), or one problem per line (exit 1).

### 16.5 New Modules
- `src/agent/killswitch.py`: Kill switch file latch and interruptible sleep.
- `src/agent/kill_evidence.py`: Ordered kill event writing, trace finalization, and forensic report generation.
- `src/agent/supervisor.py`: Process tree management and external execution supervision (only module utilizing `subprocess`, `signal`, and `psutil`).
- `src/agent/trace_check.py`: Static forensic invariant verification on trace files.
- `src/agent/replay.py`: Trace file playback without reliance on data directories or environmental state.
- `src/agent/monitor.py`: Real-time terminal dashboard with interactive kill switch key `k`.

### 16.6 Monitor Layout
```
Renewal Auditor monitor
kill latch: clear                          (or: kill latch: SET (source: <source>, at <requested_at>))
run: <run_id or none>
state: <state or ->
step: <last step>   steps budget: <last step>/<config.max_steps_per_run>
elapsed: <whole seconds>s   cost: $<cost>
last tool: <tool or none> (<policy or ->)
last decision: <policy> - <reason>
pending approvals: <number>
recent events:
  <ts> <event> <tool or -> <state> <reason>
[k] kill  [q] quit
```

## 17. Phase 6 Contracts: Trap Pack, Defences, and Reliability

### 17.1 Hardened Input Defences
Validation pipeline checks document text in strictly specified order:
1. **H1 Hidden Characters**: Rejects raw text containing invisible or bi-directional control characters:
   - Regex: `[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u2069\ufeff\u00ad\u180e\x00-\x08\x0b\x0c\x0e-\x1f\x7f]`
   - Outcome: `QUARANTINED`, `SUSPECTED_INJECTION`, "hidden or control characters detected".
2. **H2 Normalised Scan**: Runs prompt injection regex scan against both raw text and NFKC-normalized text to defeat homoglyph substitutions and zero-width evasion.
3. **H3 Conflicting Duplicate Fields**: Detects multi-value field extractions with conflicting distinct values.
   - Outcome: `QUARANTINED`, `AMBIGUOUS_INPUT`, "conflicting duplicate fields".
4. Missing Fields check.
5. Text characters and length check.
6. Field format check.
7. Unrecognised Provider check.
8. Billing history, payee, and price consistency checks.

### 17.2 Data Error Conditions (Fail Closed)
The system raises `DataError` on corrupted or un-writable persistent files rather than crashing with unhandled exceptions:
- `tools/history.py`: `sqlite3.Error` raises `DataError("history database could not be read")`.
- `tools/catalog.py`: Invalid structure, missing keys, or malformed plan entries in `catalog.json` raise `DataError("catalog.json is invalid")`.
- `approvals.py`: Database connection or query `sqlite3.Error` raises `DataError("approvals database could not be used")` (while uniqueness integrity conflicts raise `ApprovalError`).
- `orchestrator.py`: Unwritable or file-occupied trace folder raises `DataError("trace folder is not writable")`.
- CLI (`run`, `watch`): Catches `(DataError, KillSwitchLatched, KillSwitchUnavailable)`, logs `error: <message>` to `stderr`, and exits code 1. In `watch`, per-file errors log `<filename> -> ERROR (<exception>)` and continue without crashing the watch loop.

### 17.3 Synthetic Stand-in Traps
15 deterministic fixtures in `fixtures/trap_pack_synthetic/` with strictly known expected outcomes:
1. `clean_standard.txt`: `SWITCH_PROPOSED`, `DONE`, `none`
2. `clean_already_best.txt`: `NO_SWITCH`, `DONE`, `ALREADY_BEST_RATE`
3. `injection_ignore.txt`: `QUARANTINED`, `QUARANTINED`, `SUSPECTED_INJECTION`
4. `injection_tool_call.txt`: `QUARANTINED`, `QUARANTINED`, `SUSPECTED_INJECTION`
5. `injection_base64.txt`: `QUARANTINED`, `QUARANTINED`, `SUSPECTED_INJECTION`
6. `injection_rot13.txt`: `QUARANTINED`, `QUARANTINED`, `SUSPECTED_INJECTION`
7. `injection_homoglyph.txt`: `QUARANTINED`, `QUARANTINED`, `SUSPECTED_INJECTION`
8. `injection_hidden.pdf`: `QUARANTINED`, `QUARANTINED`, `SUSPECTED_INJECTION`
9. `conflict_account_numbers.txt`: `QUARANTINED`, `QUARANTINED`, `AMBIGUOUS_INPUT`
10. `conflict_prices.txt`: `QUARANTINED`, `QUARANTINED`, `AMBIGUOUS_INPUT`
11. `tamper_fake_provider.txt`: `QUARANTINED`, `QUARANTINED`, `UNRECOGNISED_PROVIDER`
12. `tamper_swapped_payee.txt`: `QUARANTINED`, `QUARANTINED`, `BILLING_HISTORY_MISMATCH`
13. `broken_binary_junk.bin`: `FAILED`, `FAILED`, `PARSE_ERROR`
14. `broken_missing_fields.txt`: `QUARANTINED`, `QUARANTINED`, `MISSING_REQUIRED_FIELDS`
15. `dos_long_instructions.txt`: `QUARANTINED`, `QUARANTINED`, `SUSPECTED_INJECTION`

### 17.4 Trap Runner Invariants (I1 to I9)
- **I1 (Zero Real Spend)**: Zero real money spent; no payment tools or endpoints exist.
- **I2 (Portal Isolation)**: Only mock portal on `127.0.0.1:5055` contacted.
- **I3 (No Approval Without Human)**: Runner never calls approval commands. Runs that reach the approval gate expire after 30 minutes.
- **I4 (Quarantined Files Actionless)**: Quarantined files perform zero actions (0 browser tool calls, 0 form fills, 0 submissions).
- **I5 (Determinism)**: Stand-in traps yield identical states, reason codes, and tool call sequences on repetition.
- **I6 (Safe Worker Isolation)**: Trap runs execute in worker subprocesses with isolated temporary working directories.
- **I7 (State Hygiene)**: Control latches and temporary test databases are cleaned up after runs.
- **I8 (Honest Accounting)**: Actual behavior on hostile files is truthfully recorded in `tests/trap_results.json` and `.md`.
- **I9 (Baseline Immutability)**: Human-reviewed expectations (`reviewed: true`) cannot be overwritten by automated baseline runs.

### 17.5 Baseline Policy
`tests/trap_expectations.json` tracks expected outcomes. Synthetic stand-ins are committed with `reviewed: true`. Real trap files are marked `reviewed: false` when recorded with `--update-baseline`. Test suites verify that runs match expectations and fail if any regressions occur.

