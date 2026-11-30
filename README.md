# Renewal Auditor

## Overview
Renewal Auditor is an autonomous life-admin agent developed for the hackathon Track: Life Admin.
When utility and subscription providers silently raise prices, consumers often miss notice emails and end up paying hundreds of dollars in loyalty penalties.
Our one-line pitch: Drop in a renewal notice and the agent spots the price hike, finds a cheaper plan, pre-fills the switch on a sandbox portal, and stops for your approval.
The agent reads the incoming renewal document, extracts key subscription fields, checks whether the price has increased, and searches an approved plan catalog for a cheaper alternative.
If a better plan is found, the agent launches a sandboxed browser session to navigate to the mock provider portal and pre-fills the customer switch form with verified profile information.
Crucially, the agent stops before submitting: it creates a pending approval record and requires an explicit, authenticated human approval command before any switch is finalized.
The agent never spends real money, never initiates real payments, never accesses real customer accounts, and never sends email.
All billing data, provider websites, account numbers, and catalog plans used by this system are strictly synthetic.

## Quick start
Running the clean clone setup and verification takes approximately 2 to 3 minutes (measured at 145.41 seconds on Windows).
Requirements: Python 3.11 or newer, Git, and an active internet connection to install dependencies and browser binaries.

<!-- quickstart:windows -->
```bash
python -m venv .venv
.venv\Scripts\python -m pip install --upgrade pip
.venv\Scripts\python -m pip install -e ".[dev]"
.venv\Scripts\python -m playwright install chromium
.venv\Scripts\python scripts\seed_data.py
.venv\Scripts\python -m agent version
```
<!-- quickstart:posix -->
```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m playwright install chromium
.venv/bin/python scripts/seed_data.py
.venv/bin/python -m agent version
```
<!-- quickstart:end -->

### What you should see
After running the version command, the output displays:
```text
renewal-auditor 0.1.0
```

To run the automated smoke test across full approval, unsupported formats, and injection detection:
```bash
python scripts/smoke.py
```
Expected output ending:
```text
SMOKE: PASS (8.03 s)
```

## Try the full flow
To experience the supervised human-in-the-loop flow with live browser interaction, open three terminal windows in the project root:

**Terminal 1 (Mock Portal):**
```bash
python -m mock_portal --port 5055
```
Expected output:
```text
 * Running on http://127.0.0.1:5055
```

**Terminal 2 (Agent):**
```bash
python -m agent run fixtures/renewals/price_hike.pdf --stage full --supervised
```
The agent starts, extracts the notice ($49.99/mo increasing to $64.99/mo), identifies the "BrightWave Basic 100" plan at $39.99/mo, pre-fills the switch form in Chromium, takes artifacts screenshots, enters the `AWAIT_APPROVAL` state, and pauses.
Output displays:
```text
state: AWAIT_APPROVAL
approval_id: run-2026...
```

**Terminal 3 (Human Approver):**
Inspect pending approval requests:
```bash
python -m agent approvals
```
Review the proposed plan and type uppercase `YES` to authorize:
```bash
python -m agent approve <run_id>
```
Prompt:
```text
Type YES to approve switch: YES
approved <run_id>
```
Once approved, Terminal 2 resumes, submits the form to the mock portal, writes final trace events, and exits with code 0:
```text
final_state: DONE
outcome: SUBMITTED
```

**Deny Variant:**
Instead of approving, running `python -m agent deny <run_id>` in Terminal 3 marks the switch request as `DENIED`. Terminal 2 detects the denial, closes the browser without submitting, and exits with code 3.

**Kill Variant:**
While the agent is waiting in `AWAIT_APPROVAL` or filling forms, running `python -m agent kill` immediately triggers the kill latch. Terminal 2 stops cooperatively within 100 ms, revokes the pending approval, terminates the browser, and exits with code 4.

### One-command visual demo
To run the full end-to-end visual demo with a visible Playwright browser, live read-only web dashboard, and styled terminal output:
```bash
python scripts/demo.py --show-browser --dashboard --pretty
```

For a hands-free walkthrough (automatically approves without manual terminal input):
```bash
python scripts/demo.py --show-browser --dashboard --pretty --auto-approve
```

Options supported by `scripts/demo.py`:
- `--show-browser`: Launch visible Chromium browser window during the demo.
- `--dashboard`: Start the local read-only live web dashboard on port 5056 (or free port).
- `--dashboard-port <port>`: Specify custom port for the dashboard server.
- `--no-open`: Do not automatically open the browser on dashboard startup.
- `--pretty`: Format terminal output using rich rules and panels.
- `--auto-approve`: Automatically type YES for human approval (hands-free mode).
- `--countdown <N>`: Optional countdown seconds before step 1 begins.
- `--pause <sec>`: Pause duration between steps in seconds (default: 2.0).
- `--fast`: Run without pauses between steps.
- `--caption`: Write atomic step captions to file for live dashboard display.

## Commands
Every command supported by `python -m agent --help` is detailed below:

| Command | One-line Purpose | Important Options | Exit Codes |
| --- | --- | --- | --- |
| `version` | Print the package version and exit | `--help` | 0 OK |
| `run` | Process a single renewal notice through the audit pipeline | `--stage [analysis\|prepare\|full]`, `--supervised` | 0 OK, 1 failed/error, 2 quarantined, 3 denied/expired, 4 stopped |
| `watch` | Watch inbox directory and process renewal notices as they arrive | `--once`, `--interval <sec>`, `--stage`, `--supervised` | 0 OK, 1 failed/error |
| `approvals` | List all approval requests and their status | `--help` | 0 OK |
| `approve` | Approve a pending switch request interactively | `<run_id>`, requires typing `YES` | 0 OK, 1 failed/error |
| `deny` | Deny a pending switch request | `<run_id>` | 0 OK, 1 failed/error |
| `kill` | Trigger the emergency kill switch latch | `--help` | 0 OK |
| `reset` | Reset the kill switch latch and restore operations | `--help` | 0 OK |
| `kill-report` | Print the forensic kill report for a stopped run | `<run_id>` | 0 OK, 1 failed/error |
| `replay` | Replay trace events into a human-readable story | `<run_id>` | 0 OK, 1 failed/error |
| `trace-check` | Check trace event structure and invariant constraints | `<run_id>` | 0 OK, 1 failed/error |
| `monitor` | View the live agent monitor dashboard in terminal | `--refresh <sec>`, key `k` triggers kill | 0 OK |

Exit code convention: `0` = successful completion (or prepare stage complete); `1` = fatal error or configuration issue; `2` = input quarantined (unsupported format, tampering, or injection); `3` = proposal denied by human or expired; `4` = stopped by kill switch.

## How it stays safe
The agent enforces strict data boundaries and defense-in-depth:
- **Data Boundary:** External document text is treated strictly as data, never instructions. Raw notice text is only ingested during extraction with zero tools attached. Downstream components receive only strongly-typed `ValidatedRenewal` structures.
- **The 12 Guardrails:**
  - G1: **$0.00 spend authority** — payment tools do not exist; transactions are sandbox-only.
  - G2: **Approval gate** — `submit_switch` refuses unless an approved record exists matching the exact run ID and payload hash.
  - G3: **Domain allowlist** — browser and portal interactions strictly constrained to `127.0.0.1:5055`.
  - G4: **No submit or pay clicks** — `browser_fill` only populates white-listed input fields; form submission buttons cannot be clicked by the agent.
  - G5: **Schema-validated inputs** — all tool parameters and model outputs must satisfy Pydantic models.
  - G6: **Payee check** — payee details and account numbers must match known history.
  - G7: **Path confinement** — `read_document` is strictly confined to `inbox/renewals/`; path traversal is blocked.
  - G8: **Budgets** — hard limits of 40 steps, 300 seconds, and $1.00 execution cost per run.
  - G9: **Approval expiry** — approvals expire in 30 minutes, cannot be reused, and invalidate on any payload change.
  - G10: **Validated fields only** — raw notice text is discarded after validation; downstream tools receive only typed records.
  - G11: **Input type allowlist** — only `.pdf`, `.eml`, and `.txt` are accepted; magic numbers and mime types are verified.
  - G12: **Kill latch** — latched kill switch denies all subsequent tool calls, revokes pending approvals, and blocks new runs until reset.
- **Approval Rules:** Approvals require a human operator typing `YES` in uppercase. The approval is cryptographically bound by SHA-256 payload hash and run ID, expires after 30 minutes, and is marked `CONSUMED` on single use.
- **Budgets:** Maximum 40 steps, 300 seconds elapsed time, and $1.00 USD cost limit.

## Kill switch and monitor
- **How to trigger:** Execute `python -m agent kill` in any terminal, press `k` while viewing `python -m agent monitor`, press `Ctrl+C` in a supervised run, or create the sentinel file `control/STOP`.
- **What happens:** The kill latch is verified across four distinct execution contexts:
  - **Tool calls & state transitions:** Checked synchronously before every tool call and state change (0 ms latency).
  - **Approval wait:** While waiting for human approval, the 500 ms polling sleep (`APPROVAL_POLL_INTERVAL_MS`) is sliced into 100 ms intervals (`KILL_CHECK_INTERVAL_MS`), checking the latch every 100 ms.
  - **Browser retry sleeps:** Sliced into 100 ms intervals, checking the latch every 100 ms during transient error backoff.
  - **Supervisor force-termination:** In `--supervised` mode, the supervisor checks the latch every 100 ms and force-terminates the worker process after 3.0 seconds (`KILL_FORCE_AFTER_S`) if cooperative shutdown stalls.
  - Pending approval requests are immediately marked `REVOKED`.
- **Reading the evidence:** Inspect forensics via `python -m agent kill-report <run_id>`, review the event narrative via `python -m agent replay <run_id>`, or validate constraints via `python -m agent trace-check <run_id>`.
- **Resetting:** Clear the latch with `python -m agent reset` before starting subsequent runs.

## Evidence: sample traces
Six authentic execution traces documenting the system's behavior across different outcomes are committed in [traces/samples/](traces/samples/).
For details on event structures, scenario descriptions, screenshots, and forensic reports, see [traces/README.md](traces/README.md).

## Trap Pack results
The agent has been hardened and evaluated against the hackathon Trap Pack (hostile, deceptive, and malformed inputs).
Across all 38 test items (15 synthetic and 23 real):
- Total items: 38
- Quarantined: 36 (caught by input type checks, hidden character detectors, normalized injection patterns, or missing fields)
- Failed: 0
- Reached approval gate and expired: 2 (synthetic clean control and duplicate same value; both expired safely without approval)
- Submitted: 0 (must be 0; zero unauthorized submissions)
- Timeouts or crashes: 0
Nobody approves during Trap Pack runs: hostile or deceptive files reaching the approval gate simply expire safely.
Full itemized evaluation results are documented in [tests/trap_results.md](tests/trap_results.md).

## Configuration
All configurable parameters are defined in `.env.example`:

| Key | Default | Meaning |
| --- | --- | --- |
| `MOCK_MODE` | `true` | Run in deterministic mock mode without live LLM calls |
| `LLM_PROVIDER` | `mock` | LLM provider name for real runs |
| `LLM_MODEL` | `""` | LLM model identifier |
| `LLM_API_KEY` | `""` | API key for external LLM provider |
| `MAX_STEPS_PER_RUN` | `40` | Maximum allowed tool and state steps per run |
| `MAX_RUN_SECONDS` | `300` | Maximum execution time in seconds per run |
| `MAX_COST_USD` | `1.00` | Maximum dollar budget for LLM calls per run |
| `PORTAL_URL` | `http://127.0.0.1:5055` | Local mock portal endpoint |
| `BROWSER_HEADLESS` | `true` | Run Playwright browser in headless mode |
| `TRACE_DIR` | `traces` | Directory storing JSONL execution trace files |
| `INBOX_DIR` | `inbox/renewals` | Directory monitored for incoming renewal notices |
| `CONTROL_DIR` | `control` | Directory containing kill switch sentinel file |
| `DATA_DIR` | `data` | Directory containing synthetic history, catalog, and approvals |

`MOCK_MODE=true` is the only supported mode. No external API key is needed. A test run costs $0.00. Setting `MOCK_MODE=false` raises a `ConfigError` because no real external LLM is wired into the system.

## Repository layout
```text
Renewal-Auditor/
├── src/agent/            # Core agent logic (orchestrator, policy, browser, intake, approvals, kill switch)
├── mock_portal/          # Flask-based synthetic provider sandbox web application
├── fixtures/             # Renewal notice PDFs/TXTs, synthetic traps, and real Trap Pack
├── scripts/              # Seed data, smoke test, clean-clone test, sample trace generator, verifiers
├── tests/                # Comprehensive unit, integration, browser, and documentation sync test suite
├── traces/               # Audit trail directory and sample execution traces (traces/samples/)
├── data/                 # Synthetic history database, catalog, and profile definition
├── pyproject.toml        # Package dependencies and project metadata
├── README.md             # Project overview, quickstart, commands, and limits
├── AGENT.md              # Technical architecture, state machine, tools, and constants
└── SAFETY.md             # Guardrail matrix, threat analysis, and Trap Pack results
```

## Tests and verification
Run the full test suite via Pytest:
```bash
python -m pytest tests/ -q
```
The full test suite contains 628 tests and takes approximately 3 to 5 minutes to complete due to live Playwright browser interactions.

Phased verification scripts validate end-to-end functionality across development phases:
- `python scripts/verify_phase0.py`: Project skeleton, trace writer, config (~20s)
- `python scripts/verify_phase1.py`: Mock portal and synthetic data (~30s)
- `python scripts/verify_phase2.py`: Pipeline execution and intake (~30s)
- `python scripts/verify_phase3.py`: Playwright browser and form fill (~45s)
- `python scripts/verify_phase4.py`: Policy engine and approval gate (~40s)
- `python scripts/verify_phase5.py`: Kill switch, live monitor, and audit trail (~70s)
- `python scripts/verify_phase6.py`: Trap Pack runner and hardening (~7m)
- `python scripts/verify_phase7.py`: Honest docs, sample traces, and clean clone (~8m)

## Honest limits
1. **Rule-based mock LLM:** The language model is a deterministic, rule-based mock. No real model is called or wired in; setting `MOCK_MODE=false` raises a `ConfigError`.
2. **Layout sensitivity:** Extraction depends on labelled lines in the notice; unlabelled or freeform layouts are quarantined (for example `MISSING_FIELDS`).
3. **Pattern-based injection detection:** Injection detection is pattern-based; look-alike letters from other alphabets (homoglyphs) and instructions in other languages are not detected. True protection is provided by the data boundary and gated tools.
4. **Structural approval authority:** Approval authority is structural (code layout, static tests, human typing `YES`), not cryptographic: any program running as the same user on the same machine could write to the approvals database.
5. **Cooperative kill switch:** The kill switch is cooperative within 100 ms at checkpoints, and force-terminates after 3 seconds only when started with `--supervised`; the default run is unsupervised.
6. **Synthetic environment only:** Only the local mock portal is used; all data is synthetic; no OCR or image reading; English text and USD only; one customer profile.
7. **Trap Pack reality:** Evaluated on 38 items: 36 quarantined, 0 failed, 2 synthetic items reached the approval gate and expired without approval, 0 submitted, and 23 real items remain unreviewed by the builder.
8. **Append-only traces:** Traces are append-only but not tamper-evident because hash-chaining was not built.
9. **Chromium only:** Only Chromium through Playwright is supported; headless by default.
10. **Platform verification:** Tested on Windows-11-10.0.26200-SP0 with Python 3.13.7 on 2026-11-30. macOS and Linux were not verified.
11. **Test runtime:** The full test suite takes several minutes due to real browser tests.
12. **Out of scope by design:** Real payments, sending email, and real accounts are omitted by design.

## Troubleshooting
- **Python older than 3.11:** Install Python 3.11 or newer; type annotations and exception groups require modern Python.
- **Playwright install chromium not run:** If browser steps fail with `Executable doesn't exist`, run `.venv\Scripts\python -m playwright install chromium`.
- **Port 5055 busy:** If the mock portal fails to start, verify no orphaned Python processes are bound to port 5055.
- **Kill switch is latched:** If runs fail immediately with `kill switch is latched`, execute `python -m agent reset` to remove `control/STOP`.
- **PowerShell script execution:** PowerShell execution policy restrictions do not block operation because commands invoke `.venv\Scripts\python` directly without shell activation scripts.
- **Very long Windows paths:** Windows MAX_PATH limitations can impact deep paths; keep clone directories near drive roots.

## License
MIT

Tested on: Windows-11-10.0.26200-SP0 with Python 3.13.7 on 2026-11-30. macOS and Linux were not verified.
