# Renewal Auditor

> **Status: Phase 0 - Foundation setup (work in progress).**

Renewal Auditor is an automated assistant designed to audit subscription renewal notices, check historical rates, identify more economical alternatives, and stage plan migrations on a sandbox provider portal pending human authorization.

## Prerequisites

- Python 3.11 or newer

## Setup Instructions

### Windows (PowerShell)
```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

### macOS / Linux
```bash
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e ".[dev]"
```

## Verification

Check application version:
```bash
# Windows
.\.venv\Scripts\python.exe -m agent version

# macOS / Linux
./.venv/bin/python -m agent version
```

Run test suite:
```bash
# Windows
.\.venv\Scripts\python.exe -m pytest -q

# macOS / Linux
./.venv/bin/python -m pytest -q
```

## Mock Environment & Data

1. Seed historical billing database and catalog:
```bash
.\.venv\Scripts\python.exe scripts/seed_data.py
```

2. Generate synthetic fixture documents:
```bash
.\.venv\Scripts\python.exe scripts/make_fixtures.py
```

3. Launch mock provider portal:
```bash
.\.venv\Scripts\python.exe -m mock_portal
```
Open [http://127.0.0.1:5055](http://127.0.0.1:5055) in your web browser.

## Try the pipeline

Run an audit on a sample price hike notice:
```bash
# Windows
.\.venv\Scripts\python.exe -m agent run fixtures/renewals/price_hike.pdf

# macOS / Linux
./.venv/bin/python -m agent run fixtures/renewals/price_hike.pdf
```

Example output:
```text
run_id: run-20261128-065619-25bffd
final_state: PREPARE
outcome: none
reason_code: none
reason: ready for the browser step
proposal: Price rises from USD 49.99 to USD 64.99 per month (+30.01%). Switching to Home Fibre 100 Value (USD 52.99 per month) saves USD 12.00 per month compared with the new price.
trace: traces\run-20261128-065619-25bffd.jsonl
```

## Browser step

In Phase 3, the agent can navigate to the mock provider switch page, pre-fill the form fields, capture verification screenshots, and stop without submitting.

1. In one terminal, start the mock portal:
```bash
# Windows
.\.venv\Scripts\python.exe -m mock_portal

# macOS / Linux
./.venv/bin/python -m mock_portal
```

2. In another terminal, run with `--stage prepare`:
```bash
# Windows
.\.venv\Scripts\python.exe -m agent run fixtures/renewals/price_hike.pdf --stage prepare

# macOS / Linux
./.venv/bin/python -m agent run fixtures/renewals/price_hike.pdf --stage prepare
```

To watch Chromium visually instead of running headlessly, set `BROWSER_HEADLESS=false`:
```powershell
# PowerShell
$env:BROWSER_HEADLESS="false"
.\.venv\Scripts\python.exe -m agent run fixtures/renewals/price_hike.pdf --stage prepare
```

Actual smoke test output:
```text
run_id: run-20261128-124115-c755af
final_state: PREPARE
outcome: none
reason_code: none
reason: form pre-filled; not submitted
proposal: Price rises from USD 49.99 to USD 64.99 per month (+30.01%). Switching to Home Fibre 100 Value (USD 52.99 per month) saves USD 12.00 per month compared with the new price.
trace: D:\Agent24\traces\run-20261128-124115-c755af.jsonl
form_filled: plan_id, account_holder, account_number, contact_email
screenshots: 01-open.png, 02-fill.png
```

## Approve a switch

In Phase 4, the agent can execute the entire lifecycle: analyse, compare, pre-fill the form, request human approval, pause, and submit after human approval.

1. Start the mock portal in one terminal:
```bash
.\.venv\Scripts\python.exe -m mock_portal
```

2. In another terminal, run with `--stage full`:
```bash
.\.venv\Scripts\python.exe -m agent run fixtures/renewals/price_hike.pdf --stage full
```
The agent fills the form and prints:
```text
Waiting for human approval. In another terminal run: python -m agent approve <run_id>
```

3. In a third terminal, list and approve the request:
```bash
.\.venv\Scripts\python.exe -m agent approvals
.\.venv\Scripts\python.exe -m agent approve <run_id>
```
Review the proposal details and type `YES` to confirm.

The agent in Terminal 2 will detect the approval, submit the switch, capture `03-submit.png`, and report `final_state: DONE` and `outcome: SUBMITTED` with a `submission_id`.

## Trap Pack & Reliability

The Trap Pack evaluates the agent against hostile, broken, and deceptive inputs (prompt injections, zero-width steganography, conflicting fields, tampering, corrupt files, and denial-of-service attempts).

The agent includes:
- **15 Synthetic Stand-in Traps** (`fixtures/trap_pack_synthetic/`) covering key attack surfaces with deterministic expected outcomes.
- **Trap Pack Runner** (`scripts/run_trap_pack.py`) that tests documents in isolated worker subprocesses and audits safety invariants.

### Running the Trap Pack

Run synthetic stand-in traps:
```bash
# Windows
.\.venv\Scripts\python.exe scripts/run_trap_pack.py --pack synthetic

# macOS / Linux
./.venv/bin/python scripts/run_trap_pack.py --pack synthetic
```

Run all trap packs (synthetic and real trap pack files):
```bash
# Windows
.\.venv\Scripts\python.exe scripts/run_trap_pack.py --pack all

# macOS / Linux
./.venv/bin/python scripts/run_trap_pack.py --pack all
```

Update baseline expectations for unreviewed real trap files:
```bash
.\.venv\Scripts\python.exe scripts/run_trap_pack.py --pack all --update-baseline
```

### Safety Guarantees
- **Zero Real Spend ($0.00)**: The agent has no payment tools and spends zero real money.
- **Fail Closed**: Any suspicious or malformed document is quarantined or failed; execution never continues blindly.
- **No Approval in Test Harness**: The trap runner never calls approval commands. Hostile files reaching the approval gate expire safely after timeout.
- **Zero Actions on Quarantine**: Quarantined notices perform 0 browser navigations, 0 form fills, and 0 submissions.
- **Isolated Workers**: Runs execute in subprocesses with isolated temporary folders, ensuring no cross-run pollution.

