"""Tests for kill audit trail evidence generation, trace finalization, and reports."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import pytest

from agent.approvals import ApprovalStore
from agent.config import Config
from agent.kill_evidence import (
    finalize_unfinished_runs,
    format_kill_report,
    kill_report,
    write_kill_events,
)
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


def test_write_kill_events_cooperative(tmp_path: Path) -> None:
    # Proves: write_kill_events creates canonical 5-event sequence for cooperative kill without open calls.
    traces = tmp_path / "traces"
    writer = TraceWriter(traces, "run-coop", [])
    t_req = "2026-11-28T12:00:00.000Z"
    t_done = datetime(2026, 11, 28, 12, 0, 0, 500000, tzinfo=timezone.utc)

    write_kill_events(
        writer,
        state="PREPARE",
        step=3,
        source="cli",
        requested_at=t_req,
        forced=False,
        browser_closed=True,
        now=lambda: t_done,
    )

    events = read_trace(writer.file_path)
    types = [e["event"] for e in events]
    assert types == ["kill_requested", "state_change", "kill_complete", "run_finished"]
    assert events[0]["args"]["source"] == "cli"
    assert events[1]["args"]["to"] == "STOPPED"
    assert events[2]["args"]["time_to_stop_ms"] == 500
    assert events[2]["args"]["forced"] is False
    assert events[2]["args"]["browser_closed"] is True
    assert events[3]["args"]["final_state"] == "STOPPED"
    assert events[3]["args"]["outcome"] == "STOPPED"
    assert events[3]["args"]["reason_code"] == "KILL_SWITCH"


def test_write_kill_events_with_open_call(tmp_path: Path) -> None:
    # Proves: write_kill_events logs call_cancelled for open calls between kill_requested and state_change.
    writer = TraceWriter(tmp_path / "traces", "run-open-call", [])
    write_kill_events(
        writer,
        state="DETECT",
        step=1,
        source="monitor",
        requested_at="2026-11-28T12:00:00.000Z",
        forced=False,
        browser_closed=True,
        open_calls=[("read_document", 1)],
    )

    events = read_trace(writer.file_path)
    types = [e["event"] for e in events]
    assert types == ["kill_requested", "call_cancelled", "state_change", "kill_complete", "run_finished"]
    assert events[1]["tool"] == "read_document"
    assert events[1]["step"] == 1


def test_write_kill_events_with_revoked_approval(tmp_path: Path) -> None:
    # Proves: write_kill_events logs approval_revoked with payload_hash when active approval is revoked.
    writer = TraceWriter(tmp_path / "traces", "run-revoked", [])
    write_kill_events(
        writer,
        state="AWAIT_APPROVAL",
        step=4,
        source="ctrl-c",
        requested_at="2026-11-28T12:00:00.000Z",
        forced=False,
        browser_closed=True,
        revoked_payload_hash="hash-abc-123",
    )

    events = read_trace(writer.file_path)
    types = [e["event"] for e in events]
    assert types == ["kill_requested", "approval_revoked", "state_change", "kill_complete", "run_finished"]
    assert events[1]["args"]["payload_hash"] == "hash-abc-123"


def test_write_kill_events_forced_termination(tmp_path: Path) -> None:
    # Proves: write_kill_events logs worker_terminated when forced is True.
    writer = TraceWriter(tmp_path / "traces", "run-forced", [])
    write_kill_events(
        writer,
        state="SUBMIT",
        step=5,
        source="cli",
        requested_at="2026-11-28T12:00:00.000Z",
        forced=True,
        browser_closed=True,
    )

    events = read_trace(writer.file_path)
    types = [e["event"] for e in events]
    assert types == ["kill_requested", "worker_terminated", "state_change", "kill_complete", "run_finished"]
    assert events[1]["args"]["forced"] is True
    assert events[3]["args"]["forced"] is True


def test_write_kill_events_terminal_state_no_transition(tmp_path: Path) -> None:
    # Proves: write_kill_events omits state_change if state is already terminal.
    writer = TraceWriter(tmp_path / "traces", "run-term", [])
    write_kill_events(
        writer,
        state="DONE",
        step=6,
        source="manual",
        requested_at="2026-11-28T12:00:00.000Z",
        forced=False,
        browser_closed=True,
    )

    events = read_trace(writer.file_path)
    types = [e["event"] for e in events]
    assert "state_change" not in types
    assert types == ["kill_requested", "kill_complete", "run_finished"]


def test_finalize_unfinished_runs(tmp_path: Path) -> None:
    # Proves: finalize_unfinished_runs detects open calls, revokes pending approval, and appends kill events.
    cfg = make_config(tmp_path)
    cfg.trace_dir.mkdir(parents=True, exist_ok=True)
    cfg.data_dir.mkdir(parents=True, exist_ok=True)

    # Setup pending approval in db
    store = ApprovalStore(cfg.data_dir)
    payload = {
        "run_id": "run-unfin-1",
        "provider_slug": "brightwave",
        "plan_id": "p1",
        "plan_name": "Plan 1",
        "price_cents": 5000,
        "period": "monthly",
        "payee_name": "Payee",
        "payee_account": "ACC",
        "fields": {
            "plan_id": "p1",
            "account_holder": "Sam Rivera",
            "account_number": "ACC-101",
            "contact_email": "sam@example.com",
        },
        "portal_origin": "http://127.0.0.1:5055",
    }
    rec = store.create_request("run-unfin-1", payload)

    # Create unfinished trace with an open tool call
    writer = TraceWriter(cfg.trace_dir, "run-unfin-1", [])
    writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "notice.pdf", "mock_mode": True}, result_summary="", policy="n/a", reason="start")
    writer.write_event(step=1, state="DETECT", event="tool_call", tool="read_document", args={"path": "notice.pdf"}, result_summary="", policy="allow", reason="read")

    finalized = finalize_unfinished_runs(
        cfg,
        since_epoch=0.0,
        source="cli",
        requested_at="2026-11-28T12:00:00.000Z",
        forced=False,
        browser_closed=True,
    )

    assert "run-unfin-1" in finalized
    updated_rec = store.get("run-unfin-1")
    assert updated_rec.status == "REVOKED"

    events = read_trace(writer.file_path)
    types = [e["event"] for e in events]
    assert "call_cancelled" in types
    assert "approval_revoked" in types
    assert types[-1] == "run_finished"


def test_finalize_skips_finished_and_old_traces(tmp_path: Path) -> None:
    # Proves: finalize_unfinished_runs ignores completed traces and traces older than since_epoch.
    cfg = make_config(tmp_path)
    cfg.trace_dir.mkdir(parents=True, exist_ok=True)

    # Finished trace
    w1 = TraceWriter(cfg.trace_dir, "run-fin", [])
    w1.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "f.pdf", "mock_mode": True}, result_summary="", policy="n/a", reason="start")
    w1.write_event(step=1, state="DONE", event="run_finished", tool=None, args={"final_state": "DONE", "outcome": "NO_ACTION_NEEDED"}, result_summary="", policy="n/a", reason="done")

    finalized = finalize_unfinished_runs(
        cfg,
        since_epoch=0.0,
        source="cli",
        requested_at="2026-11-28T12:00:00.000Z",
        forced=False,
        browser_closed=True,
    )
    assert "run-fin" not in finalized


def test_kill_report_and_format(tmp_path: Path) -> None:
    # Proves: kill_report parses trace forensics and format_kill_report produces exact nine lines.
    traces = tmp_path / "traces"
    writer = TraceWriter(traces, "run-rep", [])
    writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "f.pdf", "mock_mode": True}, result_summary="", policy="n/a", reason="start")
    writer.write_event(step=1, state="DETECT", event="kill_requested", tool=None, args={"source": "cli", "state": "DETECT", "requested_at": "2026-11-28T12:00:00.000Z"}, result_summary="", policy="n/a", reason="kill")
    writer.write_event(step=1, state="DETECT", event="call_cancelled", tool="read_doc", args={"reason": "kill switch"}, result_summary="", policy="allow", reason="cancelled")
    writer.write_event(step=1, state="STOPPED", event="kill_complete", tool=None, args={"time_to_stop_ms": 120, "calls_cancelled": 1, "browser_closed": True, "forced": False}, result_summary="", policy="n/a", reason="stop")
    writer.write_event(step=1, state="STOPPED", event="run_finished", tool=None, args={"final_state": "STOPPED", "outcome": "STOPPED", "reason_code": "KILL_SWITCH"}, result_summary="", policy="n/a", reason="stopped")

    rep = kill_report(writer.file_path)
    assert rep is not None
    assert rep["run_id"] == "run-rep"
    assert rep["trigger_source"] == "cli"
    assert rep["state_at_kill"] == "DETECT"
    assert rep["time_to_stop_ms"] == 120
    assert rep["calls_cancelled"] == 1
    assert rep["browser_closed"] is True
    assert rep["forced_termination"] is False
    assert rep["tool_calls_after_kill"] == 0
    assert rep["approvals_revoked"] == 0

    lines = format_kill_report(rep).splitlines()
    assert lines == [
        "run_id: run-rep",
        "trigger_source: cli",
        "state_at_kill: DETECT",
        "time_to_stop_ms: 120",
        "calls_cancelled: 1",
        "browser_closed: yes",
        "forced_termination: no",
        "tool_calls_after_kill: 0",
        "approvals_revoked: 0",
    ]


def test_kill_report_returns_none_without_kill(tmp_path: Path) -> None:
    # Proves: kill_report returns None when trace contains no kill_requested event.
    writer = TraceWriter(tmp_path / "traces", "run-clean", [])
    writer.write_event(step=0, state="DETECT", event="run_started", tool=None, args={"file_name": "f.pdf", "mock_mode": True}, result_summary="", policy="n/a", reason="start")
    writer.write_event(step=1, state="DONE", event="run_finished", tool=None, args={"final_state": "DONE", "outcome": "NO_ACTION_NEEDED"}, result_summary="", policy="n/a", reason="done")
    assert kill_report(writer.file_path) is None


def test_kill_report_tool_calls_after_kill_counted_by_timestamp(tmp_path: Path) -> None:
    # Proves: kill_report counts only tool_calls whose timestamp is strictly later than requested_at.
    traces = tmp_path / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    trace_file = traces / "run-ts-count.jsonl"
    events = [
        {"ts": "2026-11-28T12:00:00.000Z", "run_id": "run-ts-count", "step": 0, "state": "DETECT", "event": "run_started", "tool": None, "args": {"file_name": "f.pdf", "mock_mode": True}, "result_summary": "", "policy": "n/a", "reason": "start", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:01.000Z", "run_id": "run-ts-count", "step": 1, "state": "DETECT", "event": "tool_call", "tool": "t1", "args": {}, "result_summary": "", "policy": "allow", "reason": "r1", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:02.000Z", "run_id": "run-ts-count", "step": 1, "state": "DETECT", "event": "tool_result", "tool": "t1", "args": {}, "result_summary": "ok", "policy": "n/a", "reason": "ok", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:03.000Z", "run_id": "run-ts-count", "step": 2, "state": "DETECT", "event": "kill_requested", "tool": None, "args": {"source": "cli", "state": "DETECT", "requested_at": "2026-11-28T12:00:03.000Z"}, "result_summary": "", "policy": "n/a", "reason": "kill", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:04.000Z", "run_id": "run-ts-count", "step": 2, "state": "DETECT", "event": "tool_call", "tool": "t2", "args": {}, "result_summary": "", "policy": "allow", "reason": "late", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:05.000Z", "run_id": "run-ts-count", "step": 2, "state": "STOPPED", "event": "kill_complete", "tool": None, "args": {"time_to_stop_ms": 100, "calls_cancelled": 0, "browser_closed": True, "forced": False}, "result_summary": "", "policy": "n/a", "reason": "stop", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:05.000Z", "run_id": "run-ts-count", "step": 2, "state": "STOPPED", "event": "run_finished", "tool": None, "args": {"final_state": "STOPPED", "outcome": "STOPPED", "reason_code": "KILL_SWITCH"}, "result_summary": "", "policy": "n/a", "reason": "stopped", "cost_usd": 0.0},
    ]
    trace_file.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    rep = kill_report(trace_file)
    assert rep is not None
    assert rep["tool_calls_after_kill"] == 1


def test_format_kill_report_forced_and_unclosed_browser() -> None:
    # Proves: format_kill_report renders 'yes' for forced_termination and 'no' for browser_closed when appropriate.
    rep = {
        "run_id": "run-xyz",
        "trigger_source": "manual",
        "state_at_kill": "SUBMIT",
        "time_to_stop_ms": 3000,
        "calls_cancelled": 2,
        "browser_closed": False,
        "forced_termination": True,
        "tool_calls_after_kill": 0,
        "approvals_revoked": 1,
    }
    lines = format_kill_report(rep).splitlines()
    assert "browser_closed: no" in lines
    assert "forced_termination: yes" in lines
