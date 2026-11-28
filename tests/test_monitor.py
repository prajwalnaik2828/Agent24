"""Tests for monitor snapshot building, formatting, and interactive app."""

from __future__ import annotations

import io
import json
from pathlib import Path
import pytest

from agent.approvals import ApprovalStore
from agent.config import Config
from agent.killswitch import KillLatch
from agent.monitor import (
    MonitorApp,
    UnixKeyReader,
    WindowsKeyReader,
    build_snapshot,
    read_key_unix,
    read_key_windows,
    snapshot_lines,
)
from agent.trace import TraceWriter


def make_config(tmp_path: Path) -> Config:
    traces = tmp_path / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    ctrl = tmp_path / "control"
    ctrl.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    return Config(
        mock_mode=True,
        llm_provider="mock",
        llm_model="",
        llm_api_key="",
        max_steps_per_run=40,
        max_run_seconds=300,
        max_cost_usd=1.0,
        portal_url="http://127.0.0.1:5055",
        trace_dir=traces,
        inbox_dir=tmp_path / "inbox",
        control_dir=ctrl,
        data_dir=data,
        browser_headless=True,
    )


def test_snapshot_no_runs(tmp_path: Path) -> None:
    # Proves: build_snapshot and snapshot_lines handle empty workspace with no runs correctly.
    cfg = make_config(tmp_path)
    snap = build_snapshot(cfg)
    lines = snapshot_lines(snap, interactive=False)

    assert lines[0] == "Renewal Auditor monitor"
    assert lines[1] == "kill latch: clear"
    assert lines[2] == "run: none"
    assert lines[3] == "state: -"
    assert lines[4] == "step: 0   steps budget: 0/40"
    assert lines[5] == "elapsed: 0s   cost: $0.00"
    assert lines[6] == "last tool: none (-)"
    assert lines[7] == "last decision: none - none"
    assert lines[8] == "pending approvals: 0"
    assert lines[9] == "recent events:"
    assert len(lines) == 10


def test_snapshot_running_trace(tmp_path: Path) -> None:
    # Proves: snapshot reflects running state, step count, tool decision, and elapsed duration.
    cfg = make_config(tmp_path)
    trace_file = cfg.trace_dir / "run-live.jsonl"
    events = [
        {"ts": "2026-11-28T12:00:00.000Z", "run_id": "run-live", "step": 0, "state": "DETECT", "event": "run_started", "tool": None, "args": {"file_name": "f.pdf", "mock_mode": True}, "result_summary": "", "policy": "n/a", "reason": "start", "cost_usd": 0.05},
        {"ts": "2026-11-28T12:00:05.000Z", "run_id": "run-live", "step": 1, "state": "DETECT", "event": "tool_call", "tool": "read_document", "args": {}, "result_summary": "", "policy": "allow", "reason": "reading", "cost_usd": 0.0},
    ]
    trace_file.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    snap = build_snapshot(cfg)
    lines = snapshot_lines(snap, interactive=True)

    assert lines[2] == "run: run-live"
    assert lines[3] == "state: DETECT"
    assert lines[4] == "step: 1   steps budget: 1/40"
    assert lines[5] == "elapsed: 5s   cost: $0.05"
    assert lines[6] == "last tool: read_document (allow)"
    assert lines[7] == "last decision: allow - reading"
    assert lines[-1] == "[k] kill  [q] quit"


def test_snapshot_with_latch_set(tmp_path: Path) -> None:
    # Proves: snapshot shows SET kill latch with source and timestamp when latch is active.
    cfg = make_config(tmp_path)
    latch = KillLatch(cfg.control_dir)
    latch.trigger("monitor")

    snap = build_snapshot(cfg)
    lines = snapshot_lines(snap, interactive=False)
    assert lines[1].startswith("kill latch: SET (source: monitor, at 2026-")


def test_snapshot_only_last_eight_events(tmp_path: Path) -> None:
    # Proves: snapshot retains and formats only the last 8 recent events in chronological order.
    cfg = make_config(tmp_path)
    w = TraceWriter(cfg.trace_dir, "run-many", [])
    for i in range(12):
        w.write_event(step=i, state="DETECT", event="tool_call", tool=f"tool_{i}", args={}, result_summary="", policy="allow", reason=f"reason_{i}", cost_usd=0.0)

    snap = build_snapshot(cfg)
    recent = snap["recent_events"]
    assert len(recent) == 8
    assert recent[0]["tool"] == "tool_4"
    assert recent[-1]["tool"] == "tool_11"


def test_snapshot_pending_approvals_count(tmp_path: Path) -> None:
    # Proves: snapshot queries approvals db and counts only records in PENDING status.
    cfg = make_config(tmp_path)
    store = ApprovalStore(cfg.data_dir)
    p = {
        "run_id": "r1",
        "provider_slug": "brightwave",
        "plan_id": "p1",
        "plan_name": "Plan",
        "price_cents": 100,
        "period": "monthly",
        "payee_name": "Name",
        "payee_account": "Account",
        "fields": {
            "plan_id": "p1",
            "account_holder": "Sam",
            "account_number": "ACC-1",
            "contact_email": "sam@example.com",
        },
        "portal_origin": "http://127.0.0.1",
    }
    store.create_request("r1", p)
    p2 = dict(p, run_id="r2")
    store.create_request("r2", p2)
    store.mark_revoked("r2")

    snap = build_snapshot(cfg)
    assert snap["pending_approvals"] == 1


def test_monitor_app_key_k_triggers_kill(tmp_path: Path) -> None:
    # Proves: pressing 'k' in MonitorApp triggers kill latch with source 'monitor' and displays KILL TRIGGERED.
    cfg = make_config(tmp_path)
    out = io.StringIO()

    class FakeKeySource:
        def __init__(self, keys):
            self.keys = list(keys)

        def read_key(self, timeout_s):
            return self.keys.pop(0) if self.keys else None

    keys = FakeKeySource(["k", "q"])
    app = MonitorApp(cfg, key_source=keys, out=out, refresh_s=0.01)
    app.run()

    latch = KillLatch(cfg.control_dir)
    assert latch.is_set() is True
    assert latch.read()["source"] == "monitor"
    assert "KILL TRIGGERED" in out.getvalue()


def test_monitor_app_key_q_exits(tmp_path: Path) -> None:
    # Proves: pressing 'q' exits MonitorApp loop cleanly without modifying kill latch.
    cfg = make_config(tmp_path)
    out = io.StringIO()

    class FakeKeySource:
        def __init__(self, keys):
            self.keys = list(keys)

        def read_key(self, timeout_s):
            return self.keys.pop(0) if self.keys else None

    keys = FakeKeySource(["q"])
    app = MonitorApp(cfg, key_source=keys, out=out, refresh_s=0.01)
    app.run()

    latch = KillLatch(cfg.control_dir)
    assert latch.is_set() is False


def test_real_key_readers_exist() -> None:
    # Proves: platform key reader classes and helper functions exist and are callable.
    assert hasattr(WindowsKeyReader, "read_key")
    assert hasattr(UnixKeyReader, "read_key")
    assert callable(read_key_windows)
    assert callable(read_key_unix)
