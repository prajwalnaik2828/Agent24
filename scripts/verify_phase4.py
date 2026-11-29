"""Phase 4 verification script: policy engine, approval gate, and gated submit."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from agent.approvals import (
    ApprovalStore,
    REQUIRED_PAYLOAD_KEYS,
    canonical_payload_json,
    payload_hash,
)
from agent.config import Config, load_config
from agent.context import RunContext
from agent.errors import ApprovalError, BrowserError
from agent.executor import PolicyDenied, execute_tool
from agent.human_approval import decide
from agent.models import ApprovalRecord, RunResult, SubmitResult
from agent.orchestrator import run_document
from agent.policy import check as policy_check
from agent.states import State
from agent.tools import build_registry
from agent.tools.submit import FormSubmitter, PlaywrightSubmitter
from agent.trace import TraceWriter, read_trace
from tests.helpers_phase3 import (
    FakeBrowser,
    FakeSubmitter,
    make_data_dir,
    make_test_config,
)

TOTAL_CHECKS = 0
FAILED_CHECKS = 0


def report(name: str, passed: bool, reason: str = "") -> None:
    global TOTAL_CHECKS, FAILED_CHECKS
    TOTAL_CHECKS += 1
    if passed:
        print(f"[PASS] {name}", flush=True)
    else:
        FAILED_CHECKS += 1
        print(f"[FAIL] {name}: {reason}", flush=True)


def _hash_fixtures_and_catalog() -> tuple[dict[str, str], str]:
    fixtures_dir = PROJECT_ROOT / "fixtures"
    fixture_hashes: dict[str, str] = {}
    for p in sorted(fixtures_dir.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(fixtures_dir)).replace("\\", "/")
            fixture_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

    catalog_path = PROJECT_ROOT / "data" / "catalog.json"
    catalog_hash = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
    return fixture_hashes, catalog_hash


# Check 1: Every guardrail G1 to G9 has test coverage in tests/test_policy.py
def check_1_guardrails_coverage() -> None:
    name = "Guardrails G1-G9 test coverage in tests/test_policy.py"
    test_policy_path = PROJECT_ROOT / "tests" / "test_policy.py"
    if not test_policy_path.is_file():
        report(name, False, "tests/test_policy.py not found")
        return

    content = test_policy_path.read_text(encoding="utf-8")
    guardrails = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"]
    missing = [g for g in guardrails if g not in content]
    if missing:
        report(name, False, f"Missing mentions/tests for guardrails: {missing}")
        return
    report(name, True)


# Check 2: Approval table schema has UNIQUE on run_id and CHECK on status
def check_2_schema_constraints() -> None:
    name = "Approval table schema constraints (UNIQUE run_id, CHECK status)"
    with tempfile.TemporaryDirectory() as td:
        store = ApprovalStore(Path(td))
        conn = sqlite3.connect(store.db_path)
        try:
            row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='approvals'"
            ).fetchone()
        finally:
            conn.close()

        if not row or not row[0]:
            report(name, False, "approvals table not found in sqlite_master")
            return
        sql = row[0].upper()
        if "UNIQUE" not in sql:
            report(name, False, "UNIQUE constraint missing on run_id")
            return
        if "CHECK" not in sql or "STATUS IN" not in sql:
            report(name, False, "CHECK constraint missing on status")
            return
    report(name, True)


# Check 3: canonical_payload_json produces identical bytes regardless of key order / whitespace
def check_3_canonical_payload_json() -> None:
    name = "canonical_payload_json order and whitespace independence"
    d1 = {"b": 2, "a": 1, "nested": {"z": 10, "y": 20}}
    d2 = {"nested": {"y": 20, "z": 10}, "a": 1, "b": 2}
    b1 = canonical_payload_json(d1)
    b2 = canonical_payload_json(d2)
    if b1 != b2:
        report(name, False, f"Mismatch: {b1} != {b2}")
        return
    if " " in b1 or "\n" in b1:
        report(name, False, "Whitespace present in canonical JSON")
        return
    report(name, True)


# Check 4: An approval record cannot be created with any of the 10 required keys missing
def check_4_required_payload_keys() -> None:
    name = "Approval record creation rejects missing required keys (10 keys)"
    if len(REQUIRED_PAYLOAD_KEYS) != 10:
        report(name, False, f"Expected 10 required keys, found {len(REQUIRED_PAYLOAD_KEYS)}")
        return

    base_payload = {
        "run_id": "r-01",
        "provider_slug": "brightwave",
        "plan_id": "bw-100",
        "plan_name": "Fibre 100",
        "price_cents": 5000,
        "period": "monthly",
        "payee_name": "Brightwave Ltd",
        "payee_account": "BW-1234",
        "fields": {"plan_id": "bw-100"},
        "portal_origin": "http://127.0.0.1:5055",
    }
    with tempfile.TemporaryDirectory() as td:
        store = ApprovalStore(Path(td))
        for key in REQUIRED_PAYLOAD_KEYS:
            bad_payload = dict(base_payload)
            del bad_payload[key]
            try:
                store.create_request(f"r-{key}", bad_payload)
                report(name, False, f"Did not raise ValueError when missing key: {key}")
                return
            except ValueError:
                pass
    report(name, True)


# Check 5: In ApprovalStore, decide() DOES NOT EXIST (static check)
def check_5_no_decide_in_approval_store() -> None:
    name = "ApprovalStore has no decide() method (agent cannot approve/deny)"
    if hasattr(ApprovalStore, "decide") or "decide" in ApprovalStore.__dict__:
        report(name, False, "ApprovalStore has decide method!")
        return
    report(name, True)


# Check 6: human_approval.py is imported ONLY by src/agent/cli.py and test files
def check_6_human_approval_import_boundary() -> None:
    name = "human_approval.py imported only by cli.py and tests"
    src_dir = PROJECT_ROOT / "src"
    violations: list[str] = []

    for py_file in src_dir.rglob("*.py"):
        if py_file.name in ("human_approval.py", "cli.py"):
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if "human_approval" in alias.name:
                        violations.append(f"{py_file.name}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if node.module and "human_approval" in node.module:
                    violations.append(f"{py_file.name}: from {node.module} import ...")

    if violations:
        report(name, False, f"Illegal human_approval imports found: {violations}")
        return
    report(name, True)


# Check 7: PlaywrightSubmitter is the ONLY class in src/ that calls .click() on submit
def check_7_single_submit_clicker() -> None:
    name = "PlaywrightSubmitter is the only class calling .click() in src/"
    src_dir = PROJECT_ROOT / "src"
    click_calls: list[str] = []

    for py_file in src_dir.rglob("*.py"):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Attribute) and func.attr == "click":
                    if py_file.name != "submit.py":
                        click_calls.append(f"{py_file.name} line {node.lineno}")

    if click_calls:
        report(name, False, f"Unauthorized .click() calls found in: {click_calls}")
        return
    report(name, True)


# Check 8: Spend authority is checked: submit_switch has no amount argument and no tool spends money
def check_8_spend_authority_zero() -> None:
    name = "Spend authority is $0.00 (no tool takes amount or spends money)"
    with tempfile.TemporaryDirectory() as td:
        cfg = make_test_config(Path(td))
        reg = build_registry(cfg, browser=FakeBrowser(), submitter=FakeSubmitter(), with_approval=True)
        money_words = ["amount", "spend", "pay", "charge", "card", "fund"]

        for tool_name, tool_fn in reg._tools.items():
            for word in money_words:
                if word in tool_name.lower():
                    report(name, False, f"Tool {tool_name} implies spend capability")
                    return
            sig = inspect.signature(tool_fn)
            for param_name in sig.parameters:
                if any(w in param_name.lower() for w in ["amount", "cents", "price", "dollars"]):
                    if tool_name == "submit_switch":
                        report(name, False, f"submit_switch has spend parameter {param_name}")
                        return
    report(name, True)


def _valid_test_payload(run_id: str, origin: str) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "provider_slug": "brightwave",
        "plan_id": "bw-fibre-100-value",
        "plan_name": "Home Fibre 100 Value",
        "price_cents": 5299,
        "period": "monthly",
        "payee_name": "Brightwave Internet Ltd",
        "payee_account": "BW-2200-8841",
        "fields": {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-ACCT-100234",
            "contact_email": "sam.rivera@example.com",
        },
        "portal_origin": origin,
    }


# Check 9: Stage full with human approval creates exactly 29 trace events and DONE
def check_9_trace_29_events_approved() -> None:
    name = "Stage full approved run produces exactly 29 trace events and DONE"
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        data_dir = make_data_dir(tmp_path)
        traces_dir = tmp_path / "traces"
        cfg = make_test_config(data_dir, trace_dir=traces_dir)
        inbox_doc = cfg.inbox_dir / "price_hike.pdf"
        shutil.copy2(PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf", inbox_doc)

        store = ApprovalStore(data_dir)
        submitter = FakeSubmitter()
        browser = FakeBrowser()

        def on_wait(rec: ApprovalRecord) -> None:
            decide(data_dir, rec.run_id, "APPROVED")

        res = run_document(
            cfg,
            inbox_doc,
            stage="full",
            browser=browser,
            submitter=submitter,
            store=store,
            on_waiting=on_wait,
        )

        if res.final_state not in (State.DONE, "DONE"):
            report(name, False, f"Expected final state DONE, got {res.final_state}")
            return
        if res.outcome != "SUBMITTED":
            report(name, False, f"Expected outcome SUBMITTED, got {res.outcome}")
            return

        events = read_trace(res.trace_path)
        if len(events) != 29:
            report(name, False, f"Expected exactly 29 trace events, got {len(events)}")
            return
    report(name, True)


# Check 10: Stage full with denial creates exactly 26 trace events and DENIED
def check_10_trace_26_events_denied() -> None:
    name = "Stage full denied run produces exactly 26 trace events and DENIED"
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        data_dir = make_data_dir(tmp_path)
        traces_dir = tmp_path / "traces"
        cfg = make_test_config(data_dir, trace_dir=traces_dir)
        inbox_doc = cfg.inbox_dir / "price_hike.pdf"
        shutil.copy2(PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf", inbox_doc)

        store = ApprovalStore(data_dir)
        submitter = FakeSubmitter()
        browser = FakeBrowser()

        def on_wait(rec: ApprovalRecord) -> None:
            decide(data_dir, rec.run_id, "DENIED")

        res = run_document(
            cfg,
            inbox_doc,
            stage="full",
            browser=browser,
            submitter=submitter,
            store=store,
            on_waiting=on_wait,
        )

        if res.final_state not in (State.DENIED, "DENIED"):
            report(name, False, f"Expected final state DENIED, got {res.final_state}")
            return
        if res.outcome != "DENIED":
            report(name, False, f"Expected outcome DENIED, got {res.outcome}")
            return

        events = read_trace(res.trace_path)
        if len(events) != 26:
            report(name, False, f"Expected exactly 26 trace events, got {len(events)}")
            return
    report(name, True)


# Check 11: Stage full with expiry creates exactly 26 trace events and EXPIRED
def check_11_trace_26_events_expired() -> None:
    name = "Stage full expired run produces exactly 26 trace events and EXPIRED"
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        data_dir = make_data_dir(tmp_path)
        traces_dir = tmp_path / "traces"
        cfg = make_test_config(data_dir, trace_dir=traces_dir)
        inbox_doc = cfg.inbox_dir / "price_hike.pdf"
        shutil.copy2(PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf", inbox_doc)

        t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
        current_time = [t0]

        store = ApprovalStore(data_dir, now=lambda: current_time[0])
        submitter = FakeSubmitter()
        browser = FakeBrowser()

        def _sleep_advancer(seconds: float) -> None:
            current_time[0] += timedelta(minutes=31)

        res = run_document(
            cfg,
            inbox_doc,
            stage="full",
            browser=browser,
            submitter=submitter,
            store=store,
            now_fn=lambda: current_time[0],
            sleep_fn=_sleep_advancer,
        )

        if res.final_state not in (State.EXPIRED, "EXPIRED"):
            report(name, False, f"Expected final state EXPIRED, got {res.final_state}")
            return
        if res.outcome != "EXPIRED":
            report(name, False, f"Expected outcome EXPIRED, got {res.outcome}")
            return

        events = read_trace(res.trace_path)
        if len(events) != 26:
            report(name, False, f"Expected exactly 26 trace events, got {len(events)}")
            return
    report(name, True)


# Check 12: Human wait time is not counted against run budget
def check_12_wait_time_not_counted_against_budget() -> None:
    name = "Human wait time excluded from run budget"
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        cfg = make_test_config(tmp_path)
        writer = TraceWriter(cfg.trace_dir, "run-wait-test")

        curr = 1000.0

        def clock() -> float:
            return curr

        ctx = RunContext(run_id="run-wait-test", config=cfg, trace=writer, started_at=curr, clock=clock)

        # Advance 2 seconds active time
        curr += 2.0
        if abs(ctx.active_seconds() - 2.0) > 0.1:
            report(name, False, f"Initial active seconds mismatch: {ctx.active_seconds()}")
            return

        # Simulate 10 seconds of human waiting
        ctx.waiting_seconds += 10.0
        curr += 10.0

        # Active seconds should still be ~2 seconds, not 12
        if abs(ctx.active_seconds() - 2.0) > 0.1:
            report(name, False, f"Active seconds counted waiting time: {ctx.active_seconds()}")
            return
    report(name, True)


# Check 13: Form modification between fill and submit raises error and leaves approval UNCONSUMED
def check_13_form_modification_preserves_approval() -> None:
    name = "Form modification aborts submit and preserves unconsumed approval"
    with tempfile.TemporaryDirectory() as td:
        tmp_path = Path(td)
        data_dir = make_data_dir(tmp_path)
        cfg = make_test_config(data_dir)
        run_id = "run-tamper"
        writer = TraceWriter(cfg.trace_dir, run_id)
        ctx = RunContext(run_id=run_id, config=cfg, trace=writer)

        store = ApprovalStore(data_dir)

        class TamperedPage:
            def __init__(self, fields: dict[str, str], url: str) -> None:
                self._fields = fields
                self.url = url

            def input_value(self, selector: str) -> str:
                return self._fields.get(selector.lstrip("#"), "")

        class TamperedBrowser:
            def __init__(self, page: TamperedPage) -> None:
                self.page = page

            def screenshot(self, label: str) -> str:
                return "03-submit.png"

        tampered_fields = {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-TAMPERED-999",
            "contact_email": "sam.rivera@example.com",
        }
        mock_page = TamperedPage(tampered_fields, f"{cfg.portal_url}/provider/brightwave/switch")
        submitter = PlaywrightSubmitter(browser=TamperedBrowser(mock_page), store=store)  # type: ignore[arg-type]
        reg = build_registry(cfg, browser=FakeBrowser(), with_approval=True, submitter=submitter, store=store)

        p = _valid_test_payload(run_id, cfg.portal_url)
        execute_tool(ctx, "request_approval", {"payload": p}, registry=reg)
        decide(data_dir, run_id, "APPROVED")

        try:
            execute_tool(ctx, "submit_switch", {"run_id": run_id, "payload": p}, registry=reg)
            report(name, False, "submit_switch succeeded despite tampered form")
            return
        except BrowserError as e:
            if "form changed since approval" not in str(e):
                report(name, False, f"Unexpected error message: {e}")
                return

        rec = store.get(run_id)
        if rec.status != "APPROVED":
            report(name, False, f"Approval status changed to {rec.status}, expected APPROVED")
            return
    report(name, True)


# Check 14: Approve command rejects anything other than exact "YES"
def check_14_approve_command_requires_exact_yes() -> None:
    name = "approve command rejects anything other than exact uppercase YES"
    from typer.testing import CliRunner
    from agent.cli import app

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as td:
        data_dir = make_data_dir(Path(td))
        store = ApprovalStore(data_dir)
        p = _valid_test_payload("r-app-check", "http://127.0.0.1:5055")
        store.create_request("r-app-check", p)

        os.environ["DATA_DIR"] = str(data_dir)
        try:
            for bad_input in ["yes\n", "y\n", "NO\n", "YES please\n", "\n"]:
                res = runner.invoke(app, ["approve", "r-app-check"], input=bad_input)
                if res.exit_code == 0:
                    report(name, False, f"Command accepted bad input: {bad_input!r}")
                    return

            # Exact YES must succeed
            res = runner.invoke(app, ["approve", "r-app-check"], input="YES\n")
            if res.exit_code != 0:
                report(name, False, f"Command rejected exact YES: {res.output}")
                return
        finally:
            os.environ.pop("DATA_DIR", None)
    report(name, True)


# Check 15: Approve command has no --yes flag
def check_15_no_yes_flag_on_approve() -> None:
    name = "approve command has no --yes flag"
    from typer.testing import CliRunner
    from agent.cli import app

    runner = CliRunner()
    res = runner.invoke(app, ["approve", "r-any", "--yes"])
    if res.exit_code == 0 or "No such option: --yes" not in (res.stderr or res.output):
        report(name, False, f"approve accepted or mishandled --yes: {res.output}")
        return
    report(name, True)


# Check 16: Approvals command lists pending requests with run_id, provider, plan, expiry
def check_16_approvals_list_command() -> None:
    name = "approvals command lists pending requests with all required fields"
    from typer.testing import CliRunner
    from agent.cli import app

    runner = CliRunner()
    with tempfile.TemporaryDirectory() as td:
        data_dir = make_data_dir(Path(td))
        store = ApprovalStore(data_dir)
        p = _valid_test_payload("run-list-test", "http://127.0.0.1:5055")
        store.create_request("run-list-test", p)

        os.environ["DATA_DIR"] = str(data_dir)
        try:
            res = runner.invoke(app, ["approvals"])
            if res.exit_code != 0:
                report(name, False, f"approvals command failed: {res.output}")
                return
            out = res.output
            if "run-list-test" not in out:
                report(name, False, f"run_id missing in output: {out}")
                return
            if "PENDING" not in out:
                report(name, False, f"status missing in output: {out}")
                return
            if "bw-fibre-100-value" not in out:
                report(name, False, f"plan_id missing in output: {out}")
                return
            if "expires" not in out:
                report(name, False, f"expiry missing in output: {out}")
                return
        finally:
            os.environ.pop("DATA_DIR", None)
    report(name, True)


# Check 17: All previous tests pass
def check_17_previous_phases_pass() -> None:
    name = "All project tests pass via pytest and previous verification scripts exist"
    chained = os.environ.get("VERIFY_CHAINED") == "1"
    if chained:
        name += " (own test files; the full suite runs at the top level)"
    for s in ["verify_phase0.py", "verify_phase1.py", "verify_phase2.py", "verify_phase3.py"]:
        if not (PROJECT_ROOT / "scripts" / s).is_file():
            report(name, False, f"Missing script {s}")
            return

    phase4_files = [
        "tests/test_approvals.py",
        "tests/test_cli_approval.py",
        "tests/test_tools_approval.py",
        "tests/test_orchestrator_full.py",
        "tests/test_static_guarantees.py",
    ]
    if chained:
        cmd = [sys.executable, "-m", "pytest"] + phase4_files + ["-q"]
        timeout = 180
    else:
        cmd = [sys.executable, "-m", "pytest", "-q"]
        timeout = 1800

    proc = subprocess.run(
        cmd,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if proc.returncode != 0:
        report(name, False, f"pytest failed with code {proc.returncode}:\n{proc.stdout[-300:]}\n{proc.stderr[-300:]}")
        return

    last_line = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    has_bad = any(w in last_line for w in ["skipped", "xfailed", "error", "failed"])
    if has_bad:
        report(name, False, f"pytest reported bad status: {last_line}")
        return

    report(name, True)


def check_18_cleanliness(initial_fixtures: dict[str, str], initial_catalog: str) -> None:
    name = "Workspace integrity and directory cleanliness"
    curr_fixtures, curr_catalog = _hash_fixtures_and_catalog()
    if curr_fixtures != initial_fixtures:
        report(name, False, "fixtures modified")
        return
    if curr_catalog != initial_catalog:
        report(name, False, "catalog.json modified")
        return

    traces_dir = PROJECT_ROOT / "traces"
    if traces_dir.is_dir():
        files = [p.name for p in traces_dir.iterdir()]
        if files != [".gitkeep"]:
            report(name, False, f"traces dir not clean: {files}")
            return

    inbox_renewals = PROJECT_ROOT / "inbox" / "renewals"
    if inbox_renewals.is_dir():
        files = [p.name for p in inbox_renewals.iterdir()]
        if files != [".gitkeep"]:
            report(name, False, f"inbox/renewals dir not clean: {files}")
            return

    # Ensure data/approvals.sqlite is not present in real data dir
    real_app_db = PROJECT_ROOT / "data" / "approvals.sqlite"
    if real_app_db.exists():
        report(name, False, "data/approvals.sqlite exists in workspace data directory")
        return

    report(name, True)


def main() -> None:
    initial_fixtures, initial_catalog = _hash_fixtures_and_catalog()

    check_1_guardrails_coverage()
    check_2_schema_constraints()
    check_3_canonical_payload_json()
    check_4_required_payload_keys()
    check_5_no_decide_in_approval_store()
    check_6_human_approval_import_boundary()
    check_7_single_submit_clicker()
    check_8_spend_authority_zero()
    check_9_trace_29_events_approved()
    check_10_trace_26_events_denied()
    check_11_trace_26_events_expired()
    check_12_wait_time_not_counted_against_budget()
    check_13_form_modification_preserves_approval()
    check_14_approve_command_requires_exact_yes()
    check_15_no_yes_flag_on_approve()
    check_16_approvals_list_command()
    check_17_previous_phases_pass()
    check_18_cleanliness(initial_fixtures, initial_catalog)

    print()
    if FAILED_CHECKS == 0:
        print("PHASE 4: PASS")
        sys.exit(0)
    else:
        print(f"PHASE 4: FAIL ({FAILED_CHECKS} failed)")
        sys.exit(1)


if __name__ == "__main__":
    main()
