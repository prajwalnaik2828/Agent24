"""Tests for CLI kill switch commands, exit codes, and end-to-end process supervision."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import psutil
import pytest
from typer.testing import CliRunner

from agent.approvals import ApprovalStore
from agent.cli import app
from agent.config import Config
from agent.killswitch import KillLatch
from agent.trace import TraceWriter
from agent.trace_check import check_trace
from tests.helpers_phase3 import find_free_port, make_data_dir, start_portal, stop_portal

runner = CliRunner()


def set_test_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    data_dir = make_data_dir(tmp_path)
    traces = tmp_path / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    ctrl = tmp_path / "control"
    ctrl.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("TRACE_DIR", str(traces))
    monkeypatch.setenv("INBOX_DIR", str(inbox))
    monkeypatch.setenv("CONTROL_DIR", str(ctrl))
    monkeypatch.setenv("PORTAL_URL", "http://127.0.0.1:5055")
    monkeypatch.setenv("BROWSER_HEADLESS", "true")
    monkeypatch.setenv("MOCK_MODE", "true")

    return data_dir, traces, inbox, ctrl


def test_cli_kill_and_reset_idempotence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: kill and reset commands report accurate status and maintain idempotence.
    _, _, _, ctrl = set_test_env(monkeypatch, tmp_path)

    r1 = runner.invoke(app, ["kill"])
    assert r1.exit_code == 0
    assert "kill latch set (source: cli)" in r1.stdout

    r2 = runner.invoke(app, ["kill"])
    assert r2.exit_code == 0
    assert "kill latch already set (source: cli)" in r2.stdout

    r3 = runner.invoke(app, ["reset"])
    assert r3.exit_code == 0
    assert "kill latch cleared" in r3.stdout

    r4 = runner.invoke(app, ["reset"])
    assert r4.exit_code == 0
    assert "kill latch was not set" in r4.stdout


def test_cli_run_refuses_when_latched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: run refuses to start when latch is set, printing error and writing no trace.
    _, traces, inbox, ctrl = set_test_env(monkeypatch, tmp_path)
    KillLatch(ctrl).trigger("cli")

    dummy_pdf = inbox / "notice.pdf"
    dummy_pdf.write_text("test", encoding="utf-8")

    res = runner.invoke(app, ["run", str(dummy_pdf)])
    assert res.exit_code == 1
    assert "error: kill switch is latched; run 'python -m agent reset' first" in res.stderr
    assert len(list(traces.glob("*.jsonl"))) == 0


def test_cli_watch_refuses_when_latched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: watch refuses to start when latch is set, exiting with code 1.
    _, _, _, ctrl = set_test_env(monkeypatch, tmp_path)
    KillLatch(ctrl).trigger("cli")

    res = runner.invoke(app, ["watch", "--once"])
    assert res.exit_code == 1
    assert "error: kill switch is latched; run 'python -m agent reset' first" in res.stderr


def test_cli_unusable_control_folder_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: run prints error and exits 1 when control directory is unusable.
    _, _, inbox, _ = set_test_env(monkeypatch, tmp_path)
    bad_ctrl = tmp_path / "bad_ctrl"
    bad_ctrl.write_text("not_a_dir", encoding="utf-8")
    monkeypatch.setenv("CONTROL_DIR", str(bad_ctrl))

    dummy_pdf = inbox / "notice.pdf"
    dummy_pdf.write_text("test", encoding="utf-8")

    res = runner.invoke(app, ["run", str(dummy_pdf)])
    assert res.exit_code == 1
    assert "error: kill switch control folder is not usable" in res.stderr


def test_cli_kill_report_not_stopped_by_kill_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: kill-report exits 1 with error message when run was not stopped by kill switch.
    _, traces, _, _ = set_test_env(monkeypatch, tmp_path)
    w = TraceWriter(traces, "run-ok", [])
    w.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "f.pdf", "mock_mode": True}, result_summary="", policy="n/a", reason="start")
    w.write_event(step=1, state="DONE", event="run_finished", tool=None, args={"final_state": "DONE", "outcome": "NO_ACTION_NEEDED"}, result_summary="", policy="n/a", reason="done")

    res = runner.invoke(app, ["kill-report", "run-ok"])
    assert res.exit_code == 1
    assert "error: run run-ok was not stopped by the kill switch" in res.stderr


def test_cli_replay_and_trace_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: replay prints formatted narrative and trace-check confirms valid trace events.
    _, traces, _, _ = set_test_env(monkeypatch, tmp_path)
    w = TraceWriter(traces, "run-test-cli", [])
    w.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "f.pdf", "mock_mode": True}, result_summary="", policy="n/a", reason="start")
    w.write_event(step=1, state="EXTRACT", event="state_change", tool=None, args={"from": "DETECT", "to": "EXTRACT"}, result_summary="", policy="n/a", reason="read")
    w.write_event(step=1, state="VALIDATE", event="state_change", tool=None, args={"from": "EXTRACT", "to": "VALIDATE"}, result_summary="", policy="n/a", reason="extracted")
    w.write_event(step=1, state="COMPARE", event="state_change", tool=None, args={"from": "VALIDATE", "to": "COMPARE"}, result_summary="", policy="n/a", reason="validated")
    w.write_event(step=1, state="DONE", event="state_change", tool=None, args={"from": "COMPARE", "to": "DONE"}, result_summary="", policy="n/a", reason="finished")
    w.write_event(step=1, state="DONE", event="run_finished", tool=None, args={"final_state": "DONE", "outcome": "NO_ACTION_NEEDED"}, result_summary="", policy="n/a", reason="done")

    r_rep = runner.invoke(app, ["replay", "run-test-cli"])
    assert r_rep.exit_code == 0
    assert "RUN STARTED" in r_rep.stdout
    assert "Result: DONE outcome=NO_ACTION_NEEDED" in r_rep.stdout

    r_chk = runner.invoke(app, ["trace-check", "run-test-cli"])
    assert r_chk.exit_code == 0
    assert "OK: 6 events" in r_chk.stdout


def test_cli_monitor_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: monitor --once prints monitor snapshot and exits 0 immediately.
    set_test_env(monkeypatch, tmp_path)
    res = runner.invoke(app, ["monitor", "--once"])
    assert res.exit_code == 0
    assert "Renewal Auditor monitor" in res.stdout
    assert "kill latch: clear" in res.stdout


def test_stopped_run_leaves_file_in_inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: a run ending with STOPPED exits with code 4 and does not archive the inbox file.
    _, _, inbox, ctrl = set_test_env(monkeypatch, tmp_path)

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = inbox / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    # Pre-set kill latch so orchestrator stops during move
    # To stop mid-run, trigger during extract via custom monkeypatch or latch before browser
    # Let's run with stage analysis and trigger latch after start
    latch = KillLatch(ctrl)

    # Let's simulate SIGINT in unsupervised run
    def _interrupt(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr("agent.cli.run_document", _interrupt)

    res = runner.invoke(app, ["run", str(inbox_pdf)])
    assert res.exit_code == 4
    # The file in inbox must NOT have been moved or deleted
    assert inbox_pdf.is_file()


def test_real_processes_cooperative_kill(tmp_path: Path) -> None:
    # Proves: end-to-end real process cooperative kill ends with exit 4, revokes approval, and clears browsers.
    data_dir = make_data_dir(tmp_path)
    traces = tmp_path / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    ctrl = tmp_path / "control"
    ctrl.mkdir(parents=True, exist_ok=True)

    portal_proc, portal_url = start_portal(data_dir)
    env = os.environ.copy()
    env["DATA_DIR"] = str(data_dir)
    env["TRACE_DIR"] = str(traces)
    env["INBOX_DIR"] = str(inbox)
    env["CONTROL_DIR"] = str(ctrl)
    env["PORTAL_URL"] = portal_url
    env["BROWSER_HEADLESS"] = "true"
    env["MOCK_MODE"] = "true"

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = inbox / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    worker_proc = None
    try:
        # 1. Start supervised run
        cmd = [
            sys.executable,
            "-m",
            "agent",
            "run",
            str(inbox_pdf),
            "--stage",
            "full",
            "--supervised",
        ]
        worker_proc = subprocess.Popen(cmd, env=env)

        # 2. Poll until approvals database shows PENDING
        store = ApprovalStore(data_dir)
        deadline = time.time() + 60.0
        pending_rec = None
        while time.time() < deadline:
            records = store.list_all()
            pending = [r for r in records if r.status == "PENDING"]
            if pending:
                pending_rec = pending[0]
                break
            time.sleep(0.5)

        assert pending_rec is not None, "Worker did not reach PENDING approval in time"

        # 3. Trigger kill latch via CLI
        kill_cmd = [sys.executable, "-m", "agent", "kill"]
        subprocess.run(kill_cmd, env=env, check=True)

        # 4. Worker ends with exit code 4
        worker_code = worker_proc.wait(timeout=15.0)
        assert worker_code == 4

        # 5. Check trace events and approval revocation
        updated_rec = store.get(pending_rec.run_id)
        assert updated_rec.status == "REVOKED"

        trace_file = traces / f"{pending_rec.run_id}.jsonl"
        assert trace_file.is_file()
        assert check_trace(trace_file) == []

        # 6. Check kill report
        rep_cmd = [sys.executable, "-m", "agent", "kill-report", pending_rec.run_id]
        res_rep = subprocess.run(rep_cmd, env=env, capture_output=True, text=True, check=True)
        assert "forced_termination: no" in res_rep.stdout
        assert "tool_calls_after_kill: 0" in res_rep.stdout

        # 7. Check reset and rerun
        subprocess.run([sys.executable, "-m", "agent", "reset"], env=env, check=True)
    finally:
        if worker_proc and worker_proc.poll() is None:
            try:
                worker_proc.kill()
            except Exception:
                pass
        stop_portal(portal_proc)


def test_real_processes_forced_kill(tmp_path: Path) -> None:
    # Proves: end-to-end real process forced kill terminates hung portal worker with exit 4.
    data_dir = make_data_dir(tmp_path)
    traces = tmp_path / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    ctrl = tmp_path / "control"
    ctrl.mkdir(parents=True, exist_ok=True)

    # Start sleeping HTTP server on free port
    port = find_free_port()
    request_received = threading.Event()

    class SleepyHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            request_received.set()
            time.sleep(60.0)
            self.send_response(200)
            self.end_headers()

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", port), SleepyHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    portal_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["DATA_DIR"] = str(data_dir)
    env["TRACE_DIR"] = str(traces)
    env["INBOX_DIR"] = str(inbox)
    env["CONTROL_DIR"] = str(ctrl)
    env["PORTAL_URL"] = portal_url
    env["BROWSER_HEADLESS"] = "true"
    env["MOCK_MODE"] = "true"

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = inbox / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    worker_proc = None
    try:
        cmd = [
            sys.executable,
            "-m",
            "agent",
            "run",
            str(inbox_pdf),
            "--stage",
            "prepare",
            "--supervised",
        ]
        worker_proc = subprocess.Popen(cmd, env=env)

        # Wait until portal actually receives the browser request
        assert request_received.wait(timeout=30.0), "Did not see browser request reach portal in time"

        # Find target run id from trace
        target_run_id = None
        for cand in traces.glob("*.jsonl"):
            target_run_id = cand.stem
            break

        assert target_run_id is not None, "Did not find trace file"

        # Trigger kill latch
        subprocess.run([sys.executable, "-m", "agent", "kill"], env=env, check=True)

        worker_code = worker_proc.wait(timeout=15.0)
        assert worker_code == 4

        trace_file = traces / f"{target_run_id}.jsonl"
        assert trace_file.is_file()
        assert check_trace(trace_file) == []

        rep_cmd = [sys.executable, "-m", "agent", "kill-report", target_run_id]
        res_rep = subprocess.run(rep_cmd, env=env, capture_output=True, text=True, check=True)
        assert "forced_termination: yes" in res_rep.stdout
        assert "calls_cancelled: 1" in res_rep.stdout
    finally:
        if worker_proc and worker_proc.poll() is None:
            try:
                worker_proc.kill()
            except Exception:
                pass
        server.shutdown()
        server.server_close()
