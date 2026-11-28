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
