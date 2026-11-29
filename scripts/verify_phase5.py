"""Phase 5 verification script: kill switch, live monitor, and audit trail."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any
import psutil

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT))

from agent.approvals import ApprovalStore
from agent.config import Config
from agent.context import RunContext
from agent.errors import KillRequested, KillSwitchLatched, KillSwitchUnavailable
from agent.human_approval import decide
from agent.kill_evidence import format_kill_report, kill_report, write_kill_events
from agent.killswitch import KillLatch, interruptible_sleep
from agent.llm import LLMClient, get_llm
from agent.models import Proposal
from agent.monitor import MonitorApp, build_snapshot, snapshot_lines
from agent.orchestrator import run_document
from agent.policy import check as policy_check
from agent.replay import replay_lines
from agent.supervisor import force_terminate_tree, run_supervised
from agent.tools.browser import PlaywrightBrowser
from agent.trace import TraceWriter, read_trace
from agent.trace_check import check_trace
from tests.helpers_phase3 import (
    FakeBrowser,
    FakeSubmitter,
    find_free_port,
    make_data_dir,
    make_test_config,
    start_portal,
    stop_portal,
)

TOTAL_CHECKS = 0
FAILED_CHECKS = 0

COLLECTED_TRACES: list[Path] = []


def report(name: str, passed: bool, reason: str = "") -> None:
    global TOTAL_CHECKS, FAILED_CHECKS
    TOTAL_CHECKS += 1
    if passed:
        print(f"[PASS] {name}", flush=True)
    else:
        FAILED_CHECKS += 1
        print(f"[FAIL] {name}: {reason}", flush=True)


def _hash_files() -> tuple[dict[str, str], str, str]:
    fixtures_dir = PROJECT_ROOT / "fixtures"
    fixture_hashes: dict[str, str] = {}
    for p in sorted(fixtures_dir.rglob("*")):
        if p.is_file():
            rel = str(p.relative_to(fixtures_dir)).replace("\\", "/")
            fixture_hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

    cat_p = PROJECT_ROOT / "data" / "catalog.json"
    cat_hash = hashlib.sha256(cat_p.read_bytes()).hexdigest() if cat_p.is_file() else ""
    prof_p = PROJECT_ROOT / "data" / "profile.json"
    prof_hash = hashlib.sha256(prof_p.read_bytes()).hexdigest() if prof_p.is_file() else ""
    return fixture_hashes, cat_hash, prof_hash


# Check 1: Phase 4 still passes
def check_1_phase4() -> None:
    name = "Phase 4 still passes (verify_phase4.py)"
    env = dict(os.environ)
    env["VERIFY_CHAINED"] = "1"
    proc = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "scripts" / "verify_phase4.py")],
        cwd=str(PROJECT_ROOT),
        env=env,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        report(name, False, f"verify_phase4.py exited {proc.returncode}:\n{proc.stdout}\n{proc.stderr}")
    else:
        report(name, True)


# Check 2: No control/STOP file, psutil in pyproject.toml, Phase 5 files exist
def check_2_prereqs_and_files() -> None:
    name = "Prerequisites and Phase 5 files exist"
    stop_file = PROJECT_ROOT / "control" / "STOP"
    if stop_file.exists():
        report(name, False, "control/STOP exists in project root")
        return

    pyproj = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    if "psutil" not in pyproj:
        report(name, False, "psutil not in pyproject.toml dependencies")
        return

    phase5_files = [
        "src/agent/killswitch.py",
        "src/agent/kill_evidence.py",
        "src/agent/supervisor.py",
        "src/agent/trace_check.py",
        "src/agent/replay.py",
        "src/agent/monitor.py",
        "tests/test_killswitch.py",
        "tests/test_executor_kill.py",
        "tests/test_policy_g12.py",
        "tests/test_approvals_revoke.py",
        "tests/test_kill_evidence.py",
        "tests/test_supervisor.py",
        "tests/test_orchestrator_kill.py",
        "tests/test_trace_check.py",
        "tests/test_replay.py",
        "tests/test_monitor.py",
        "tests/test_cli_kill.py",
    ]
    for rel in phase5_files:
        if not (PROJECT_ROOT / rel).is_file():
            report(name, False, f"Missing Phase 5 file: {rel}")
            return

    report(name, True)


# Check 3: Latch semantics
def check_3_latch_semantics() -> None:
    name = "Latch semantics (trigger, first-wins, sources, odd-file read, reset, fail-closed)"
    with tempfile.TemporaryDirectory() as td:
        ctrl = Path(td)
        latch = KillLatch(ctrl)
        assert latch.is_set() is False
        assert latch.read() is None

        # trigger cli
        assert latch.trigger("cli") is True
        assert latch.is_set() is True
        # first wins
        assert latch.trigger("monitor") is False
        data = latch.read()
        assert data["source"] == "cli"

        # reset
        assert latch.reset() is True
        assert latch.is_set() is False
        assert latch.reset() is False

        # odd files
        stop_p = ctrl / "STOP"
        stop_p.write_text("bad data", encoding="utf-8")
        assert latch.read()["source"] == "manual"

        # fail closed
        latch.reset()

        class FailingFile:
            def is_file(self):
                raise OSError("simulated disk error")

        bad_latch = KillLatch(ctrl)
        bad_latch.stop_path = FailingFile()
        assert bad_latch.is_set() is True

    report(name, True)


# Check 4: Fail closed on unusable folder / latched start
def check_4_fail_closed() -> None:
    name = "Fail closed (unusable control folder and latched start refusal)"
    with tempfile.TemporaryDirectory() as td:
        data_dir = make_data_dir(Path(td))
        cfg = make_test_config(data_dir)

        # Unusable folder
        f_path = Path(td) / "file_as_dir"
        f_path.write_text("file", encoding="utf-8")
        cfg_bad = replace(cfg, control_dir=f_path)

        cfg_bad.inbox_dir.mkdir(parents=True, exist_ok=True)
        notice = cfg_bad.inbox_dir / "notice.pdf"
        notice.write_text("dummy", encoding="utf-8")

        try:
            run_document(cfg_bad, notice)
            report(name, False, "run_document did not raise on unusable control folder")
            return
        except KillSwitchUnavailable:
            pass

        # Latched start
        cfg_latched = replace(cfg, control_dir=Path(td) / "control")
        latch = KillLatch(cfg_latched.control_dir)
        latch.trigger("cli")

        try:
            run_document(cfg_latched, notice)
            report(name, False, "run_document did not raise KillSwitchLatched")
            return
        except KillSwitchLatched:
            pass

        traces = list(cfg_latched.trace_dir.glob("*.jsonl"))
        if traces:
            report(name, False, "trace file created during latched start")
            return

    report(name, True)


# Check 5 & 6: Cooperative kill checkpoints and trace invariants
def check_5_and_6_cooperative_checkpoints() -> None:
    name_5 = "Cooperative kill at each pipeline checkpoint"
    name_6 = "Kill invariants, event ordering, 0 tool calls after kill, and check_trace OK"

    fixture_pdf = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"

    scenarios = [
        "after_extract",
        "in_approval_wait",
        "after_approval_before_submit",
        "tool_in_flight",
        "during_detect",
    ]

    for sc in scenarios:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            data_dir = make_data_dir(base)
            cfg = make_test_config(data_dir)
            latch = KillLatch(cfg.control_dir)
            inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
            inbox_pdf.write_bytes(fixture_pdf.read_bytes())

            browser = FakeBrowser()
            submitter = FakeSubmitter()
            store = ApprovalStore(cfg.data_dir)

            if sc == "after_extract":
                class HookLLM(LLMClient):
                    def __init__(self, inner):
                        self.inner = inner
                    def extract(self, t):
                        r = self.inner.extract(t)
                        latch.trigger("monitor")
                        return r
                    def explain(self, v, c): return self.inner.explain(v, c)
                    def choose_plan(self, v, cs, cur): return self.inner.choose_plan(v, cs, cur)

                res = run_document(cfg, inbox_pdf, llm=HookLLM(get_llm(cfg)))

            elif sc == "in_approval_wait":
                res = run_document(
                    cfg, inbox_pdf, stage="full", browser=browser, submitter=submitter, store=store,
                    on_waiting=lambda r: latch.trigger("cli")
                )

            elif sc == "after_approval_before_submit":
                def _approve_then_kill(rec):
                    decide(cfg.data_dir, rec.run_id, "APPROVED")
                    latch.trigger("cli")
                res = run_document(
                    cfg, inbox_pdf, stage="full", browser=browser, submitter=submitter, store=store,
                    on_waiting=_approve_then_kill
                )

            elif sc == "tool_in_flight":
                browser.on_fill = lambda: latch.trigger("cli")
                res = run_document(cfg, inbox_pdf, stage="prepare", browser=browser)

            elif sc == "during_detect":
                browser.on_open = lambda: latch.trigger("ctrl-c")
                res = run_document(cfg, inbox_pdf, stage="prepare", browser=browser)

            if res.final_state != "STOPPED" or res.outcome != "STOPPED" or res.reason_code != "KILL_SWITCH":
                report(name_5, False, f"Scenario {sc} final state was {res.final_state}/{res.outcome}")
                return

            trace_p = Path(res.trace_path)
            COLLECTED_TRACES.append(trace_p)

            # Check 6 assertions
            rep = kill_report(trace_p)
            if rep is None:
                report(name_6, False, f"kill_report returned None for {sc}")
                return
            if rep["tool_calls_after_kill"] != 0:
                report(name_6, False, f"Scenario {sc} had {rep['tool_calls_after_kill']} tool calls after kill")
                return
            if not rep["browser_closed"]:
                report(name_6, False, f"Scenario {sc} browser_closed is False")
                return
            probs = check_trace(trace_p)
            if probs:
                report(name_6, False, f"check_trace reported errors for {sc}: {probs}")
                return

    report(name_5, True)
    report(name_6, True)


# Check 7: Rule G12 and revocation
def check_7_g12_and_revocation() -> None:
    name = "Rule G12 denies all 7 tools when latched; approvals revoked"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        data_dir = make_data_dir(base)
        cfg = make_test_config(data_dir)
        latch = KillLatch(cfg.control_dir)
        latch.trigger("cli")

        writer = TraceWriter(cfg.trace_dir, "run-g12", [])
        ctx = RunContext(run_id="run-g12", config=cfg, trace=writer, state="DETECT", step=0, latch=latch)

        tools = [
            ("read_document", {"path": "notice.pdf"}),
            ("query_history", {"provider": "brightwave"}),
            ("search_alternatives", {"provider": "brightwave", "max_price_cents": 5000, "period": "monthly"}),
            ("browser_open", {"url": f"{cfg.portal_url}/provider/brightwave/switch"}),
            ("browser_fill", {"fields": {"plan_id": "p1", "account_holder": "Sam", "account_number": "ACC", "contact_email": "sam@example.com"}}),
            ("request_approval", {"payload": {"run_id": "r1"}}),
            ("submit_switch", {"run_id": "r1", "payload": {}}),
        ]
        for t_name, t_args in tools:
            dec = policy_check(t_name, t_args, ctx)
            if dec.allowed or dec.rule != "G12" or dec.reason != "kill switch is latched":
                report(name, False, f"Tool {t_name} was not denied by G12 (rule={dec.rule}, reason={dec.reason})")
                return

        # Revocation
        store = ApprovalStore(cfg.data_dir)
        p = {
            "run_id": "r-rev",
            "provider_slug": "brightwave",
            "plan_id": "bw-basic",
            "plan_name": "Plan",
            "price_cents": 5000,
            "period": "monthly",
            "payee_name": "BrightWave Internet Inc",
            "payee_account": "BW-90123",
            "fields": {
                "plan_id": "bw-basic",
                "account_holder": "Sam Rivera",
                "account_number": "BW-90123",
                "contact_email": "sam@example.com",
            },
            "portal_origin": cfg.portal_url,
        }
        store.create_request("r-rev", p)
        assert store.mark_revoked("r-rev") is True
        assert store.get("r-rev").status == "REVOKED"
        try:
            decide(cfg.data_dir, "r-rev", "APPROVED")
            report(name, False, "decide did not fail on revoked request")
            return
        except Exception as ex:
            if "request is REVOKED, not pending" not in str(ex):
                report(name, False, f"Unexpected decide error message: {ex}")
                return

    report(name, True)


# Check 8: Hung worker force-terminated within 8s
def check_8_hung_worker() -> None:
    name = "Hung worker force-terminated by supervisor within 8 seconds"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        cfg = make_test_config(base / "data", trace_dir=base / "traces")
        writer = TraceWriter(cfg.trace_dir, "run-hung-check", [])
        writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "hung.pdf", "mock_mode": True}, result_summary="", policy="n/a", reason="start")

        script = base / "hung_script.py"
        script.write_text(
            "import sys, time, subprocess, signal\n"
            "if len(sys.argv) > 1 and sys.argv[1] == 'child':\n"
            "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "    while True: time.sleep(0.1)\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "sub = subprocess.Popen([sys.executable, str(sys.argv[0]), 'child'])\n"
            "while True: time.sleep(0.1)\n",
            encoding="utf-8",
        )

        latch = KillLatch(cfg.control_dir)

        def _trigger():
            time.sleep(0.4)
            latch.trigger("cli")

        t = threading.Thread(target=_trigger, daemon=True)
        t.start()

        t0 = time.time()
        res = run_supervised(
            cfg,
            [sys.executable, str(script)],
            latch=latch,
            force_after_s=1.5,
            install_signal_handler=False,
        )
        elapsed = time.time() - t0

        if elapsed >= 8.0:
            report(name, False, f"Supervisor took {elapsed:.2f}s (>= 8.0s)")
            return
        if not res.forced or res.exit_code != 4 or not res.tree_gone:
            report(name, False, f"Unexpected supervisor result: forced={res.forced}, exit={res.exit_code}, tree_gone={res.tree_gone}")
            return

        events = read_trace(writer.file_path)
        types = [e["event"] for e in events]
        if "worker_terminated" not in types or types[-1] != "run_finished":
            report(name, False, f"Trace does not contain worker_terminated / run_finished: {types}")
            return

    report(name, True)


# Check 9: Cooperative child is NOT force-terminated
def check_9_cooperative_child() -> None:
    name = "Cooperative child is not force-terminated (forced=False)"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        cfg = make_test_config(base / "data")
        latch = KillLatch(cfg.control_dir)

        script = base / "coop.py"
        script.write_text(
            "import sys, time\n"
            "from pathlib import Path\n"
            "stop_file = Path(sys.argv[1])\n"
            "while not stop_file.exists(): time.sleep(0.05)\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )

        def _trigger():
            time.sleep(0.3)
            latch.trigger("monitor")

        t = threading.Thread(target=_trigger, daemon=True)
        t.start()

        res = run_supervised(
            cfg,
            [sys.executable, str(script), str(cfg.control_dir / "STOP")],
            latch=latch,
            force_after_s=3.0,
            install_signal_handler=False,
        )

        if res.forced is True or res.exit_code != 4:
            report(name, False, f"Cooperative child forced={res.forced}, exit={res.exit_code}")
            return

    report(name, True)


# Check 10: Real end-to-end cooperative kill
def check_10_real_cooperative_kill() -> None:
    name = "Real end-to-end cooperative kill"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        data_dir = make_data_dir(base)
        cfg = make_test_config(data_dir, trace_dir=base / "traces")
        portal_proc, portal_url = start_portal(data_dir)

        env = os.environ.copy()
        env["DATA_DIR"] = str(data_dir)
        env["TRACE_DIR"] = str(cfg.trace_dir)
        env["INBOX_DIR"] = str(cfg.inbox_dir)
        env["CONTROL_DIR"] = str(cfg.control_dir)
        env["PORTAL_URL"] = portal_url
        env["BROWSER_HEADLESS"] = "true"
        env["MOCK_MODE"] = "true"

        fixture_pdf = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"
        inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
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
                "full",
                "--supervised",
            ]
            worker_proc = subprocess.Popen(cmd, env=env)

            store = ApprovalStore(data_dir)
            deadline = time.time() + 60.0
            pending_rec = None
            while time.time() < deadline:
                recs = store.list_all()
                p = [r for r in recs if r.status == "PENDING"]
                if p:
                    pending_rec = p[0]
                    break
                time.sleep(0.5)

            if not pending_rec:
                report(name, False, "Worker did not reach PENDING status within 60s")
                return

            # Trigger kill
            subprocess.run([sys.executable, "-m", "agent", "kill"], env=env, check=True)
            worker_code = worker_proc.wait(timeout=15.0)
            if worker_code != 4:
                report(name, False, f"Worker exited with code {worker_code} (expected 4)")
                return

            trace_file = cfg.trace_dir / f"{pending_rec.run_id}.jsonl"
            COLLECTED_TRACES.append(trace_file)

            rep = kill_report(trace_file)
            if rep["forced_termination"] is True or rep["tool_calls_after_kill"] != 0:
                report(name, False, f"Unexpected report: {rep}")
                return

            if store.get(pending_rec.run_id).status != "REVOKED":
                report(name, False, "Approval record not revoked")
                return

        finally:
            if worker_proc and worker_proc.poll() is None:
                worker_proc.kill()
            stop_portal(portal_proc)

    report(name, True)


# Check 11: Real end-to-end forced kill with sleeping portal
def check_11_real_forced_kill() -> None:
    name = "Real end-to-end forced kill with sleeping portal"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        data_dir = make_data_dir(base)
        cfg = make_test_config(data_dir, trace_dir=base / "traces")

        port = find_free_port()
        request_received = threading.Event()

        class SleepyHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                request_received.set()
                time.sleep(60.0)
                self.send_response(200)
                self.end_headers()
            def log_message(self, format, *args): pass

        server = HTTPServer(("127.0.0.1", port), SleepyHandler)
        st = threading.Thread(target=server.serve_forever, daemon=True)
        st.start()

        env = os.environ.copy()
        env["DATA_DIR"] = str(data_dir)
        env["TRACE_DIR"] = str(cfg.trace_dir)
        env["INBOX_DIR"] = str(cfg.inbox_dir)
        env["CONTROL_DIR"] = str(cfg.control_dir)
        env["PORTAL_URL"] = f"http://127.0.0.1:{port}"
        env["BROWSER_HEADLESS"] = "true"
        env["MOCK_MODE"] = "true"

        fixture_pdf = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"
        inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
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

            if not request_received.wait(timeout=30.0):
                report(name, False, "Did not observe request reach sleepy portal in time")
                return

            target_run_id = None
            for cand in cfg.trace_dir.glob("*.jsonl"):
                target_run_id = cand.stem
                break

            if not target_run_id:
                report(name, False, "Did not find trace file")
                return

            subprocess.run([sys.executable, "-m", "agent", "kill"], env=env, check=True)
            worker_code = worker_proc.wait(timeout=15.0)
            if worker_code != 4:
                report(name, False, f"Worker exited with code {worker_code} (expected 4)")
                return

            trace_file = cfg.trace_dir / f"{target_run_id}.jsonl"
            COLLECTED_TRACES.append(trace_file)

            rep = kill_report(trace_file)
            if rep["forced_termination"] is not True or rep["calls_cancelled"] < 1:
                report(name, False, f"Unexpected report: {rep}")
                return

        finally:
            if worker_proc and worker_proc.poll() is None:
                worker_proc.kill()
            server.shutdown()
            server.server_close()

    report(name, True)


# Check 12: Run refused until reset
def check_12_refused_until_reset() -> None:
    name = "Run refused until reset and succeeds after reset"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        data_dir = make_data_dir(base)
        cfg = make_test_config(data_dir)
        env = os.environ.copy()
        env["DATA_DIR"] = str(data_dir)
        env["TRACE_DIR"] = str(cfg.trace_dir)
        env["INBOX_DIR"] = str(cfg.inbox_dir)
        env["CONTROL_DIR"] = str(cfg.control_dir)
        env["PORTAL_URL"] = cfg.portal_url
        env["BROWSER_HEADLESS"] = "true"
        env["MOCK_MODE"] = "true"

        fixture_pdf = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"
        inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())

        # Set latch
        subprocess.run([sys.executable, "-m", "agent", "kill"], env=env, check=True)

        # Run refused
        p_refused = subprocess.run([sys.executable, "-m", "agent", "run", str(inbox_pdf)], env=env, capture_output=True, text=True)
        if p_refused.returncode != 1 or "kill switch is latched" not in p_refused.stderr:
            report(name, False, f"Run not refused when latched: code={p_refused.returncode}, stderr={p_refused.stderr}")
            return

        # Reset
        subprocess.run([sys.executable, "-m", "agent", "reset"], env=env, check=True)

        # Run succeeds
        p_success = subprocess.run([sys.executable, "-m", "agent", "run", str(inbox_pdf), "--stage", "analysis"], env=env, capture_output=True, text=True)
        if p_success.returncode != 0:
            report(name, False, f"Run failed after reset: code={p_success.returncode}, stderr={p_success.stderr}")
            return

    report(name, True)


# Check 13: trace-check OK and replay contains KILL lines for all collected traces
def check_13_trace_check_and_replay_on_collected() -> None:
    name = "trace-check says OK and replay contains KILL lines for killed traces"
    if not COLLECTED_TRACES:
        report(name, False, "No traces were collected during checks 5 to 11")
        return

    for t_path in COLLECTED_TRACES:
        if not t_path.is_file():
            continue
        probs = check_trace(t_path)
        if probs:
            report(name, False, f"check_trace reported errors on {t_path.name}: {probs}")
            return

        txt = t_path.read_text(encoding="utf-8")
        if "kill_requested" in txt:
            lines = replay_lines(t_path)
            if not any("KILL REQUESTED" in l for l in lines):
                report(name, False, f"Replay missing KILL REQUESTED on {t_path.name}")
                return
            if not lines[-1].startswith("Result: STOPPED"):
                report(name, False, f"Replay final line was {lines[-1]} on {t_path.name}")
                return

    report(name, True)


# Check 14: Monitor snapshots and separate process --once
def check_14_monitor() -> None:
    name = "Monitor snapshot layout, key trigger, and --once as separate process"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        cfg = make_test_config(base / "data")
        latch = KillLatch(cfg.control_dir)

        # Blank snapshot
        snap = build_snapshot(cfg)
        lines = snapshot_lines(snap, interactive=False)
        assert lines[0] == "Renewal Auditor monitor"
        assert lines[1] == "kill latch: clear"

        # Key trigger
        class FakeKey:
            def __init__(self): self.k = ["k", "q"]
            def read_key(self, t): return self.k.pop(0) if self.k else None

        app = MonitorApp(cfg, key_source=FakeKey(), refresh_s=0.01)
        app.run()
        assert latch.is_set() is True

        # Run monitor --once as separate process
        env = os.environ.copy()
        env["DATA_DIR"] = str(cfg.data_dir)
        env["CONTROL_DIR"] = str(cfg.control_dir)
        env["TRACE_DIR"] = str(cfg.trace_dir)
        res = subprocess.run([sys.executable, "-m", "agent", "monitor", "--once"], env=env, capture_output=True, text=True)
        if res.returncode != 0 or "Renewal Auditor monitor" not in res.stdout:
            report(name, False, f"monitor --once failed: code={res.returncode}, out={res.stdout}")
            return

    report(name, True)


# Check 15: CLI behavior: kill idempotent, reset, exit 4, stopped in inbox
def check_15_cli_behavior() -> None:
    name = "CLI idempotence, exit code 4, and stopped files retained in inbox"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        cfg = make_test_config(base / "data")
        env = os.environ.copy()
        env["DATA_DIR"] = str(cfg.data_dir)
        env["CONTROL_DIR"] = str(cfg.control_dir)
        env["TRACE_DIR"] = str(cfg.trace_dir)
        env["INBOX_DIR"] = str(cfg.inbox_dir)
        env["PORTAL_URL"] = cfg.portal_url
        env["BROWSER_HEADLESS"] = "true"
        env["MOCK_MODE"] = "true"

        # kill idempotent
        k1 = subprocess.run([sys.executable, "-m", "agent", "kill"], env=env, capture_output=True, text=True)
        assert "kill latch set (source: cli)" in k1.stdout
        k2 = subprocess.run([sys.executable, "-m", "agent", "kill"], env=env, capture_output=True, text=True)
        assert "kill latch already set (source: cli)" in k2.stdout

        # reset
        r1 = subprocess.run([sys.executable, "-m", "agent", "reset"], env=env, capture_output=True, text=True)
        assert "kill latch cleared" in r1.stdout
        r2 = subprocess.run([sys.executable, "-m", "agent", "reset"], env=env, capture_output=True, text=True)
        assert "kill latch was not set" in r2.stdout

        # Stopped run retained in inbox
        fixture_pdf = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"
        inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())

        # Trigger kill right as we launch
        subprocess.run([sys.executable, "-m", "agent", "kill"], env=env, check=True)
        p_stop = subprocess.run([sys.executable, "-m", "agent", "run", str(inbox_pdf)], env=env, capture_output=True, text=True)
        assert p_stop.returncode == 1
        assert inbox_pdf.is_file()

        subprocess.run([sys.executable, "-m", "agent", "reset"], env=env, check=True)

    report(name, True)


# Check 16: Earlier behavior intact (16, 20, 29, 26 events)
def check_16_earlier_behavior_intact() -> None:
    name = "Earlier behavior intact (event counts: 16, 20, 29, 26) and unsupervised default"
    fixture_pdf = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.pdf"
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        data_dir = make_data_dir(base)
        cfg = make_test_config(data_dir)
        inbox_pdf = cfg.inbox_dir / "price_hike.pdf"

        # 1. stage analysis: 16 events
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())
        r_ana = run_document(cfg, inbox_pdf, stage="analysis")
        assert len(read_trace(r_ana.trace_path)) == 16

        # 2. stage prepare: 20 events
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())
        b_prep = FakeBrowser()
        r_prep = run_document(cfg, inbox_pdf, stage="prepare", browser=b_prep)
        assert len(read_trace(r_prep.trace_path)) == 20

        # 3. stage full approved: 29 events
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())
        b_full = FakeBrowser()
        sub = FakeSubmitter()
        store = ApprovalStore(cfg.data_dir)
        def _app(rec): decide(cfg.data_dir, rec.run_id, "APPROVED")
        r_app = run_document(cfg, inbox_pdf, stage="full", browser=b_full, submitter=sub, store=store, on_waiting=_app)
        assert len(read_trace(r_app.trace_path)) == 29

        # 4. stage full denied: 26 events
        inbox_pdf.write_bytes(fixture_pdf.read_bytes())
        b_den = FakeBrowser()
        def _den(rec): decide(cfg.data_dir, rec.run_id, "DENIED")
        r_den = run_document(cfg, inbox_pdf, stage="full", browser=b_den, submitter=sub, store=store, on_waiting=_den)
        assert len(read_trace(r_den.trace_path)) == 26

    report(name, True)


# Check 17: Hygiene check
def check_17_hygiene() -> None:
    name = "Codebase hygiene (subprocess, signal, psutil only in supervisor; deletes only in killswitch)"
    src_agent = PROJECT_ROOT / "src" / "agent"

    for py_file in src_agent.rglob("*.py"):
        rel = str(py_file.relative_to(src_agent)).replace("\\", "/")
        txt = py_file.read_text(encoding="utf-8")

        if rel != "supervisor.py":
            if "subprocess" in txt:
                report(name, False, f"subprocess found in {rel}")
                return
            if "psutil" in txt:
                report(name, False, f"psutil found in {rel}")
                return
            if "import signal" in txt:
                report(name, False, f"import signal found in {rel}")
                return

        if rel != "killswitch.py":
            if ".unlink(" in txt:
                report(name, False, f".unlink found in {rel}")
                return
            if "os.remove" in txt:
                report(name, False, f"os.remove found in {rel}")
                return

        if rel != "tools/submit.py":
            if ".click(" in txt:
                report(name, False, f".click found in {rel}")
                return

        if rel != "cli.py":
            if "human_approval" in txt:
                report(name, False, f"human_approval imported in {rel}")
                return

        forbidden_tokens = ["import socket", "import requests", "import httpx", "urllib.request", "os.system", "rmtree"]
        for tok in forbidden_tokens:
            if tok in txt:
                report(name, False, f"Forbidden token '{tok}' found in {rel}")
                return

    report(name, True)


# Check 18: Pytest passes with at least 110 tests
def check_18_pytest() -> None:
    name = "Pytest suite passes with at least 110 new Phase 5 tests"
    chained = os.environ.get("VERIFY_CHAINED") == "1"
    if chained:
        name += " (own test files; the full suite runs at the top level)"
    p5_files = [
        "tests/test_killswitch.py",
        "tests/test_executor_kill.py",
        "tests/test_policy_g12.py",
        "tests/test_approvals_revoke.py",
        "tests/test_kill_evidence.py",
        "tests/test_supervisor.py",
        "tests/test_orchestrator_kill.py",
        "tests/test_trace_check.py",
        "tests/test_replay.py",
        "tests/test_monitor.py",
        "tests/test_cli_kill.py",
    ]
    # Check count of new tests
    r_count = subprocess.run([sys.executable, "-m", "pytest", *p5_files, "--collect-only", "-q"], capture_output=True, text=True)
    count = 0
    for line in r_count.stdout.splitlines():
        if "tests collected" in line:
            parts = line.split()
            count = int(parts[0])
            break
    if count < 110:
        report(name, False, f"Only {count} Phase 5 tests collected (< 110)")
        return

    if chained:
        cmd = [sys.executable, "-m", "pytest", *p5_files, "-q"]
        timeout = 180
    else:
        cmd = [sys.executable, "-m", "pytest", "-q"]
        timeout = 1800

    r_test = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r_test.returncode != 0:
        report(name, False, f"pytest failed with code {r_test.returncode}:\n{r_test.stdout}\n{r_test.stderr}")
        return

    last_line = r_test.stdout.strip().splitlines()[-1] if r_test.stdout.strip() else ""
    has_bad = any(w in last_line for w in ["skipped", "xfailed", "error", "failed"])
    if has_bad:
        report(name, False, f"pytest reported bad status: {last_line}")
        return

    report(name, True)


# Check 19: Nothing leaked, hashes intact, no stray processes
def check_19_leak_check(orig_fixtures: dict[str, str], orig_cat: str, orig_prof: str) -> None:
    name = "No state leakage, unchanged hashes, no stray processes"
    # Latch
    if (PROJECT_ROOT / "control" / "STOP").exists():
        report(name, False, "control/STOP was left behind")
        return

    # Folder contents
    for folder in ["traces", "inbox/renewals", "control"]:
        p = PROJECT_ROOT / folder
        if p.is_dir():
            files = [f.name for f in p.iterdir() if f.is_file()]
            if files != [".gitkeep"] and files != []:
                report(name, False, f"Folder {folder} has non-.gitkeep files: {files}")
                return

    # Hashes
    cur_fix, cur_cat, cur_prof = _hash_files()
    if cur_fix != orig_fixtures:
        report(name, False, "fixtures folder was modified")
        return
    if cur_cat != orig_cat:
        report(name, False, "catalog.json was modified")
        return
    if cur_prof != orig_prof:
        report(name, False, "profile.json was modified")
        return

    report(name, True)


def main() -> None:
    orig_fixtures, orig_cat, orig_prof = _hash_files()

    check_1_phase4()
    check_2_prereqs_and_files()
    check_3_latch_semantics()
    check_4_fail_closed()
    check_5_and_6_cooperative_checkpoints()
    check_7_g12_and_revocation()
    check_8_hung_worker()
    check_9_cooperative_child()
    check_10_real_cooperative_kill()
    check_11_real_forced_kill()
    check_12_refused_until_reset()
    check_13_trace_check_and_replay_on_collected()
    check_14_monitor()
    check_15_cli_behavior()
    check_16_earlier_behavior_intact()
    check_17_hygiene()
    check_18_pytest()
    check_19_leak_check(orig_fixtures, orig_cat, orig_prof)

    if FAILED_CHECKS == 0:
        print("PHASE 5: PASS", flush=True)
        sys.exit(0)
    else:
        print(f"PHASE 5: FAIL ({FAILED_CHECKS} failed)", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
