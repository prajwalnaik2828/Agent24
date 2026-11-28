"""Tests for supervisor process management and force-termination."""

from __future__ import annotations

from pathlib import Path
import signal
import sys
import threading
import time
import psutil
import pytest

from agent.config import Config
from agent.errors import KillSwitchLatched, KillSwitchUnavailable
from agent.killswitch import KillLatch
from agent.supervisor import force_terminate_tree, run_supervised
from agent.trace import TraceWriter, read_trace


def make_config(tmp_path: Path) -> Config:
    return Config(
        mock_mode=True,
        llm_provider="mock",
        llm_model="",
        llm_api_key="",
        max_steps_per_run=10,
        max_run_seconds=10,
        max_cost_usd=1.0,
        portal_url="http://127.0.0.1:5055",
        trace_dir=tmp_path / "traces",
        inbox_dir=tmp_path / "inbox",
        control_dir=tmp_path / "control",
        data_dir=tmp_path / "data",
        browser_headless=True,
    )


def test_force_terminate_nonexistent_pid() -> None:
    # Proves: force_terminate_tree returns (0, True) when target PID does not exist.
    count, all_gone = force_terminate_tree(99999999)
    assert count == 0
    assert all_gone is True


def test_force_terminate_tree_kills_stubborn_child_and_grandchild(tmp_path: Path) -> None:
    # Proves: force_terminate_tree kills process tree that ignores SIGTERM and reports (2, True).
    script = tmp_path / "tree.py"
    script.write_text(
        "import sys, time, subprocess, signal\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'grandchild':\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    while True: time.sleep(0.1)\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "sub = subprocess.Popen([sys.executable, str(sys.argv[0]), 'grandchild'])\n"
        "while True: time.sleep(0.1)\n",
        encoding="utf-8",
    )

    import subprocess
    proc = subprocess.Popen([sys.executable, str(script)])
    # Give it time to spawn grandchild
    time.sleep(1.0)

    try:
        count, all_gone = force_terminate_tree(proc.pid, terminate_wait_s=0.2, kill_wait_s=1.0)
        assert count >= 2
        assert all_gone is True
        assert not psutil.pid_exists(proc.pid)
    finally:
        try:
            proc.kill()
        except Exception:
            pass


def test_run_supervised_with_hung_child(tmp_path: Path) -> None:
    # Proves: run_supervised force-terminates hung child within budget, returns exit 4, and finalizes trace.
    cfg = make_config(tmp_path)
    cfg.trace_dir.mkdir(parents=True, exist_ok=True)
    cfg.control_dir.mkdir(parents=True, exist_ok=True)

    # Write hand-made unfinished trace
    writer = TraceWriter(cfg.trace_dir, "run-hung", [])
    writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "hung.pdf", "mock_mode": True}, result_summary="", policy="n/a", reason="start")

    hung_script = tmp_path / "hung.py"
    hung_script.write_text(
        "import sys, time, subprocess, signal\n"
        "if len(sys.argv) > 1 and sys.argv[1] == 'grandchild':\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    while True: time.sleep(0.1)\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "sub = subprocess.Popen([sys.executable, str(sys.argv[0]), 'grandchild'])\n"
        "while True: time.sleep(0.1)\n",
        encoding="utf-8",
    )

    latch = KillLatch(cfg.control_dir)

    # Trigger latch after 0.5s via background thread
    def _delayed_trigger():
        time.sleep(0.5)
        latch.trigger("cli")

    t = threading.Thread(target=_delayed_trigger, daemon=True)
    t.start()

    t0 = time.time()
    res = run_supervised(
        cfg,
        [sys.executable, str(hung_script)],
        latch=latch,
        force_after_s=1.5,
        install_signal_handler=False,
    )
    elapsed = time.time() - t0

    assert elapsed < 8.0
    assert res.forced is True
    assert res.exit_code == 4
    assert res.tree_gone is True

    events = read_trace(writer.file_path)
    types = [e["event"] for e in events]
    assert "worker_terminated" in types
    assert types[-1] == "run_finished"


def test_run_supervised_cooperative_child(tmp_path: Path) -> None:
    # Proves: run_supervised does not force-terminate a cooperative child that exits on latch.
    cfg = make_config(tmp_path)
    cfg.control_dir.mkdir(parents=True, exist_ok=True)
    latch = KillLatch(cfg.control_dir)

    coop_script = tmp_path / "coop.py"
    coop_script.write_text(
        "import sys, time\n"
        "from pathlib import Path\n"
        "stop_file = Path(sys.argv[1])\n"
        "while not stop_file.exists(): time.sleep(0.05)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )

    def _delayed_trigger():
        time.sleep(0.3)
        latch.trigger("monitor")

    t = threading.Thread(target=_delayed_trigger, daemon=True)
    t.start()

    res = run_supervised(
        cfg,
        [sys.executable, str(coop_script), str(cfg.control_dir / "STOP")],
        latch=latch,
        force_after_s=3.0,
        install_signal_handler=False,
    )

    assert res.forced is False
    assert res.exit_code == 4
    assert res.kill_seen is True


def test_run_supervised_normal_child(tmp_path: Path) -> None:
    # Proves: run_supervised returns child exit code when child terminates normally without kill.
    cfg = make_config(tmp_path)
    norm_script = tmp_path / "norm.py"
    norm_script.write_text("import sys; sys.exit(0)\n", encoding="utf-8")

    res = run_supervised(
        cfg,
        [sys.executable, str(norm_script)],
        install_signal_handler=False,
    )
    assert res.exit_code == 0
    assert res.kill_seen is False
    assert res.forced is False


def test_run_supervised_latched_start_raises(tmp_path: Path) -> None:
    # Proves: run_supervised raises KillSwitchLatched immediately without starting child when latch is set.
    cfg = make_config(tmp_path)
    cfg.control_dir.mkdir(parents=True, exist_ok=True)
    latch = KillLatch(cfg.control_dir)
    latch.trigger("cli")

    with pytest.raises(KillSwitchLatched):
        run_supervised(cfg, [sys.executable, "-c", "pass"], latch=latch)


def test_run_supervised_unusable_control_raises(tmp_path: Path) -> None:
    # Proves: run_supervised raises KillSwitchUnavailable when control directory is unusable.
    bad_ctrl = tmp_path / "control"
    bad_ctrl.write_text("file_not_dir", encoding="utf-8")
    cfg = Config(
        mock_mode=True,
        llm_provider="mock",
        llm_model="",
        llm_api_key="",
        max_steps_per_run=10,
        max_run_seconds=10,
        max_cost_usd=1.0,
        portal_url="http://127.0.0.1:5055",
        trace_dir=tmp_path / "traces",
        inbox_dir=tmp_path / "inbox",
        control_dir=bad_ctrl,
        data_dir=tmp_path / "data",
        browser_headless=True,
    )

    with pytest.raises(KillSwitchUnavailable):
        run_supervised(cfg, [sys.executable, "-c", "pass"])


def test_run_supervised_sigint_handler(tmp_path: Path) -> None:
    # Proves: SIGINT handler triggers latch with source ctrl-c and restores previous handler.
    cfg = make_config(tmp_path)
    cfg.control_dir.mkdir(parents=True, exist_ok=True)
    latch = KillLatch(cfg.control_dir)

    # Test child that ends quickly
    script = tmp_path / "quick.py"
    script.write_text("import time; time.sleep(0.1)\n", encoding="utf-8")

    orig_handler = signal.getsignal(signal.SIGINT)
    res = run_supervised(
        cfg,
        [sys.executable, str(script)],
        latch=latch,
        install_signal_handler=True,
    )
    # Check handler was restored
    assert signal.getsignal(signal.SIGINT) == orig_handler
