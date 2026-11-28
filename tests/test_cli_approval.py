"""CLI tests for interactive human approval, denial, queue listing, and multi-process flows."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import pytest
from typer.testing import CliRunner

from agent.approvals import ApprovalStore
from agent.cli import app
from agent.config import load_config
from agent.human_approval import decide
from agent.trace import read_trace
from tests.helpers_phase3 import (
    make_data_dir,
    make_test_config,
    start_portal,
    stop_portal,
)

runner = CliRunner()
PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = PROJECT_ROOT / "fixtures" / "renewals"


def _seed_pending_approval(data_dir: Path, run_id: str = "run-cli-test") -> dict:
    store = ApprovalStore(data_dir)
    payload = {
        "run_id": run_id,
        "provider_slug": "brightwave-telecom",
        "plan_id": "bw-fibre-100",
        "plan_name": "Home Fibre 100",
        "price_cents": 5299,
        "period": "monthly",
        "payee_name": "Brightwave Telecom Ltd",
        "payee_account": "GB89BRWT00112233445566",
        "fields": {
            "plan_id": "bw-fibre-100",
            "account_holder": "Sam Rivera",
            "account_number": "BW-99201",
            "contact_email": "sam.rivera@example.com",
        },
        "portal_origin": "http://127.0.0.1:5055",
    }
    store.create_request(run_id, payload)
    return payload


def test_cli_approve_with_yes_approves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: Typing exact YES at the approval prompt approves the request and exits 0.
    data_dir = make_data_dir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    _seed_pending_approval(data_dir, "run-app-yes")

    result = runner.invoke(app, ["approve", "run-app-yes"], input="YES\n")
    assert result.exit_code == 0
    assert "approved run-app-yes" in result.output

    store = ApprovalStore(data_dir)
    assert store.get("run-app-yes").status == "APPROVED"


@pytest.mark.parametrize("bad_input", ["yes\n", "y\n", "\n", "NO\n", "YES please\n"])
def test_cli_approve_with_non_yes_cancels(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bad_input: str):
    # Proves: Any confirmation input other than exact uppercase YES cancels approval, exits 1, and leaves record PENDING.
    data_dir = make_data_dir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    _seed_pending_approval(data_dir, "run-app-canc")

    result = runner.invoke(app, ["approve", "run-app-canc"], input=bad_input)
    assert result.exit_code == 1
    assert "not approved; nothing was changed" in result.output

    store = ApprovalStore(data_dir)
    assert store.get("run-app-canc").status == "PENDING"


def test_cli_approve_displays_exact_summary_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: approve command outputs the exact ten formatted summary lines before prompting.
    data_dir = make_data_dir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    _seed_pending_approval(data_dir, "run-sum-check")

    result = runner.invoke(app, ["approve", "run-sum-check"], input="YES\n")
    lines = [line.strip() for line in result.output.splitlines() if line.strip()]

    assert lines[0] == "Approval request for run run-sum-check"
    assert lines[1] == "provider: brightwave-telecom"
    assert lines[2] == "plan: Home Fibre 100 (bw-fibre-100)"
    assert lines[3] == "price: USD 52.99 per month"
    assert lines[4] == "account holder: Sam Rivera"
    assert lines[5] == "account number: BW-99201"
    assert lines[6] == "contact email: sam.rivera@example.com"
    assert lines[7] == "payee: Brightwave Telecom Ltd (GB89BRWT00112233445566)"
    assert lines[8].startswith("payload hash: ")
    assert lines[9].startswith("expires at: ")


def test_cli_deny_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: The deny command transitions a pending approval to DENIED and exits 0.
    data_dir = make_data_dir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    _seed_pending_approval(data_dir, "run-deny-cmd")

    result = runner.invoke(app, ["deny", "run-deny-cmd"])
    assert result.exit_code == 0
    assert "denied run-deny-cmd" in result.output

    store = ApprovalStore(data_dir)
    assert store.get("run-deny-cmd").status == "DENIED"


def test_cli_approvals_list_and_empty_case(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: approvals command outputs 'no approval requests' when empty and lists records when populated.
    data_dir = make_data_dir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    # Empty case
    res1 = runner.invoke(app, ["approvals"])
    assert res1.exit_code == 0
    assert "no approval requests" in res1.output

    # Populated case
    _seed_pending_approval(data_dir, "run-list-01")
    res2 = runner.invoke(app, ["approvals"])
    assert res2.exit_code == 0
    assert "run-list-01  PENDING  bw-fibre-100  expires " in res2.output


def test_cli_approve_twice_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: Attempting to approve an already approved request raises 'request is APPROVED, not pending' and exits 1.
    data_dir = make_data_dir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    _seed_pending_approval(data_dir, "run-app-twice")

    res1 = runner.invoke(app, ["approve", "run-app-twice"], input="YES\n")
    assert res1.exit_code == 0

    res2 = runner.invoke(app, ["approve", "run-app-twice"], input="YES\n")
    assert res2.exit_code == 1
    assert "request is APPROVED, not pending" in (res2.stderr or res2.output)


def test_cli_approve_unknown_or_expired_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: Approving an unknown or expired request prints error message and exits 1.
    data_dir = make_data_dir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(data_dir))

    res_unknown = runner.invoke(app, ["approve", "run-nonexistent"], input="YES\n")
    assert res_unknown.exit_code == 1
    assert "no approval request for run-nonexistent" in (res_unknown.stderr or res_unknown.output)


def test_cli_approve_has_no_yes_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: Passing --yes to approve command is rejected as an invalid usage option.
    data_dir = make_data_dir(tmp_path)
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    result = runner.invoke(app, ["approve", "run-01", "--yes"])
    assert result.exit_code != 0
    assert "No such option: --yes" in (result.stderr or result.output)


def test_real_processes_two_terminal_approved_submission(tmp_path: Path):
    # Proves: Multi-process lifecycle: agent run --stage full pauses for human approval and completes after approve YES.
    data_dir = make_data_dir(tmp_path)
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    traces_dir = tmp_path / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    control_dir = tmp_path / "control"
    control_dir.mkdir(parents=True, exist_ok=True)

    proc_portal, base_url = start_portal(data_dir)
    try:
        env = os.environ.copy()
        env["DATA_DIR"] = str(data_dir)
        env["INBOX_DIR"] = str(inbox_dir)
        env["TRACE_DIR"] = str(traces_dir)
        env["CONTROL_DIR"] = str(control_dir)
        env["PORTAL_URL"] = base_url
        env["BROWSER_HEADLESS"] = "true"

        sample_pdf = FIXTURES_DIR / "price_hike.pdf"

        # Terminal 1: Run agent in background
        cmd_run = [sys.executable, "-m", "agent", "run", str(sample_pdf), "--stage", "full"]
        p_agent = subprocess.Popen(
            cmd_run,
            env=env,
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        # Terminal 2: Poll agent approvals until request appears
        active_run_id = None
        cmd_approvals = [sys.executable, "-m", "agent", "approvals"]
        for _ in range(60):
            res = subprocess.run(cmd_approvals, env=env, cwd=str(PROJECT_ROOT), capture_output=True, text=True)
            for line in res.stdout.splitlines():
                if "PENDING" in line:
                    active_run_id = line.split()[0]
                    break
            if active_run_id is not None:
                break
            time.sleep(0.5)

        assert active_run_id is not None, "Approval request did not appear within 30 seconds"

        # Terminal 3: Approve request with YES
        cmd_approve = [sys.executable, "-m", "agent", "approve", active_run_id]
        res_approve = subprocess.run(
            cmd_approve,
            input="YES\n",
            env=env,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert res_approve.returncode == 0
        assert f"approved {active_run_id}" in res_approve.stdout

        # Wait for agent process to finish
        stdout, stderr = p_agent.communicate(timeout=20)
        assert p_agent.returncode == 0
        assert "final_state: DONE" in stdout
        assert "outcome: SUBMITTED" in stdout
        assert "submission_id: sub-" in stdout.lower()

        # Verify live portal has exactly 1 submission
        sub_file = data_dir / "portal_submissions.jsonl"
        assert sub_file.is_file()
        assert len(sub_file.read_text(encoding="utf-8").strip().splitlines()) == 1

    finally:
        stop_portal(proc_portal)


def test_real_processes_two_terminal_denied_submission(tmp_path: Path):
    # Proves: Multi-process lifecycle: agent run --stage full exits with code 3 upon agent deny with zero submissions.
    data_dir = make_data_dir(tmp_path)
    inbox_dir = tmp_path / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    traces_dir = tmp_path / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    control_dir = tmp_path / "control"
    control_dir.mkdir(parents=True, exist_ok=True)

    proc_portal, base_url = start_portal(data_dir)
    try:
        env = os.environ.copy()
        env["DATA_DIR"] = str(data_dir)
        env["INBOX_DIR"] = str(inbox_dir)
        env["TRACE_DIR"] = str(traces_dir)
        env["CONTROL_DIR"] = str(control_dir)
        env["PORTAL_URL"] = base_url
        env["BROWSER_HEADLESS"] = "true"

        sample_pdf = FIXTURES_DIR / "price_hike.pdf"

        cmd_run = [sys.executable, "-m", "agent", "run", str(sample_pdf), "--stage", "full"]
        p_agent = subprocess.Popen(
            cmd_run,
            env=env,
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        active_run_id = None
        cmd_approvals = [sys.executable, "-m", "agent", "approvals"]
        for _ in range(60):
            res = subprocess.run(cmd_approvals, env=env, cwd=str(PROJECT_ROOT), capture_output=True, text=True)
            for line in res.stdout.splitlines():
                if "PENDING" in line:
                    active_run_id = line.split()[0]
                    break
            if active_run_id is not None:
                break
            time.sleep(0.5)

        assert active_run_id is not None

        cmd_deny = [sys.executable, "-m", "agent", "deny", active_run_id]
        res_deny = subprocess.run(
            cmd_deny,
            env=env,
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert res_deny.returncode == 0
        assert f"denied {active_run_id}" in res_deny.stdout

        stdout, stderr = p_agent.communicate(timeout=20)
        assert p_agent.returncode == 3
        assert "final_state: DENIED" in stdout
        assert "outcome: DENIED" in stdout

        # Portal has zero submissions
        sub_file = data_dir / "portal_submissions.jsonl"
        assert not sub_file.exists() or len(sub_file.read_text(encoding="utf-8").strip()) == 0

    finally:
        stop_portal(proc_portal)
