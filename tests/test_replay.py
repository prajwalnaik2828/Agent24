"""Tests for trace narrative replay (replay_lines)."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from agent.replay import replay_lines


def test_replay_all_event_types(tmp_path: Path) -> None:
    # Proves: replay_lines formats every event type accurately and appends Result line.
    p = tmp_path / "all_events.jsonl"
    events = [
        {"ts": "2026-11-28T12:00:00.000Z", "run_id": "all_events", "step": 0, "state": "DETECT", "event": "run_started", "tool": None, "args": {"file_name": "notice.pdf", "mock_mode": True}, "result_summary": "", "policy": "n/a", "reason": "start", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:01.000Z", "run_id": "all_events", "step": 1, "state": "EXTRACT", "event": "state_change", "tool": None, "args": {"from": "DETECT", "to": "EXTRACT"}, "result_summary": "", "policy": "n/a", "reason": "read done", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:02.000Z", "run_id": "all_events", "step": 1, "state": "EXTRACT", "event": "tool_call", "tool": "read_doc", "args": {}, "result_summary": "", "policy": "allow", "reason": "reading", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:03.000Z", "run_id": "all_events", "step": 1, "state": "EXTRACT", "event": "tool_result", "tool": "read_doc", "args": {}, "result_summary": "100 chars", "policy": "n/a", "reason": "ok", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:04.000Z", "run_id": "all_events", "step": 2, "state": "EXTRACT", "event": "llm_call", "tool": None, "args": {"purpose": "extract", "attempt": 1}, "result_summary": "fields found", "policy": "n/a", "reason": "ok", "cost_usd": 0.01},
        {"ts": "2026-11-28T12:00:05.000Z", "run_id": "all_events", "step": 2, "state": "EXTRACT", "event": "retry", "tool": None, "args": {"purpose": "extract", "attempt": 2}, "result_summary": "", "policy": "n/a", "reason": "rejected", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:06.000Z", "run_id": "all_events", "step": 3, "state": "AWAIT_APPROVAL", "event": "approval_requested", "tool": None, "args": {}, "result_summary": "", "policy": "n/a", "reason": "waiting", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:07.000Z", "run_id": "all_events", "step": 3, "state": "AWAIT_APPROVAL", "event": "approval_granted", "tool": None, "args": {}, "result_summary": "", "policy": "n/a", "reason": "approved", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:08.000Z", "run_id": "all_events", "step": 3, "state": "AWAIT_APPROVAL", "event": "approval_denied", "tool": None, "args": {}, "result_summary": "", "policy": "n/a", "reason": "denied", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:09.000Z", "run_id": "all_events", "step": 3, "state": "AWAIT_APPROVAL", "event": "approval_revoked", "tool": None, "args": {}, "result_summary": "", "policy": "n/a", "reason": "revoked", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:10.000Z", "run_id": "all_events", "step": 4, "state": "QUARANTINED", "event": "quarantined", "tool": None, "args": {"code": "INJECTION"}, "result_summary": "", "policy": "n/a", "reason": "injection detected", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:11.000Z", "run_id": "all_events", "step": 5, "state": "FAILED", "event": "error", "tool": "submit", "args": {}, "result_summary": "failed", "policy": "n/a", "reason": "network down", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:12.000Z", "run_id": "all_events", "step": 6, "state": "STOPPED", "event": "kill_requested", "tool": None, "args": {"source": "cli", "state": "PREPARE"}, "result_summary": "", "policy": "n/a", "reason": "kill", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:13.000Z", "run_id": "all_events", "step": 6, "state": "STOPPED", "event": "call_cancelled", "tool": "browser_fill", "args": {}, "result_summary": "", "policy": "allow", "reason": "cancelled", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:14.000Z", "run_id": "all_events", "step": 6, "state": "STOPPED", "event": "worker_terminated", "tool": None, "args": {"forced": True}, "result_summary": "", "policy": "n/a", "reason": "killed", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:15.000Z", "run_id": "all_events", "step": 6, "state": "STOPPED", "event": "kill_complete", "tool": None, "args": {"time_to_stop_ms": 150}, "result_summary": "", "policy": "n/a", "reason": "complete", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:16.000Z", "run_id": "all_events", "step": 6, "state": "STOPPED", "event": "run_finished", "tool": None, "args": {"final_state": "STOPPED", "outcome": "STOPPED"}, "result_summary": "", "policy": "n/a", "reason": "stopped", "cost_usd": 0.0},
    ]

    p.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    lines = replay_lines(p)

    assert lines[0] == "2026-11-28T12:00:00.000Z RUN STARTED file=notice.pdf mock_mode=true"
    assert lines[1] == "2026-11-28T12:00:01.000Z STATE DETECT -> EXTRACT (read done)"
    assert lines[2] == "2026-11-28T12:00:02.000Z TOOL step=1 read_doc policy=allow (reading)"
    assert lines[3] == "2026-11-28T12:00:03.000Z RESULT step=1 read_doc 100 chars"
    assert lines[4] == "2026-11-28T12:00:04.000Z LLM extract attempt=1 (ok) fields found"
    assert lines[5] == "2026-11-28T12:00:05.000Z RETRY extract attempt=2 (rejected)"
    assert lines[6] == "2026-11-28T12:00:06.000Z APPROVAL requested (waiting)"
    assert lines[7] == "2026-11-28T12:00:07.000Z APPROVAL granted (approved)"
    assert lines[8] == "2026-11-28T12:00:08.000Z APPROVAL denied (denied)"
    assert lines[9] == "2026-11-28T12:00:09.000Z APPROVAL revoked (revoked)"
    assert lines[10] == "2026-11-28T12:00:10.000Z QUARANTINED INJECTION (injection detected)"
    assert lines[11] == "2026-11-28T12:00:11.000Z ERROR submit (network down) failed"
    assert lines[12] == "2026-11-28T12:00:12.000Z KILL REQUESTED source=cli state=PREPARE"
    assert lines[13] == "2026-11-28T12:00:13.000Z KILL CANCELLED browser_fill step=6"
    assert lines[14] == "2026-11-28T12:00:14.000Z KILL WORKER TERMINATED forced=yes"
    assert lines[15] == "2026-11-28T12:00:15.000Z KILL COMPLETE time_to_stop_ms=150"
    assert lines[16] == "2026-11-28T12:00:16.000Z RUN FINISHED state=STOPPED outcome=STOPPED (stopped)"
    assert lines[17] == "Result: STOPPED outcome=STOPPED"


def test_replay_unfinished_trace(tmp_path: Path) -> None:
    # Proves: replay_lines prints 'Result: UNFINISHED' when trace lacks run_finished event.
    p = tmp_path / "unfin.jsonl"
    events = [
        {"ts": "2026-11-28T12:00:00.000Z", "run_id": "unfin", "step": 0, "state": "DETECT", "event": "run_started", "tool": None, "args": {"file_name": "notice.pdf", "mock_mode": True}, "result_summary": "", "policy": "n/a", "reason": "start", "cost_usd": 0.0},
    ]
    p.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    lines = replay_lines(p)
    assert lines[-1] == "Result: UNFINISHED"


def test_replay_without_data_directory(tmp_path: Path) -> None:
    # Proves: replay_lines functions correctly using trace file alone without data directory.
    isolated = tmp_path / "iso_traces"
    isolated.mkdir()
    p = isolated / "iso.jsonl"
    events = [
        {"ts": "2026-11-28T12:00:00.000Z", "run_id": "iso", "step": 0, "state": "DETECT", "event": "run_started", "tool": None, "args": {"file_name": "f.pdf", "mock_mode": True}, "result_summary": "", "policy": "n/a", "reason": "start", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:01.000Z", "run_id": "iso", "step": 1, "state": "DONE", "event": "run_finished", "tool": None, "args": {"final_state": "DONE", "outcome": "SUBMITTED"}, "result_summary": "", "policy": "n/a", "reason": "ok", "cost_usd": 0.0},
    ]
    p.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    lines = replay_lines(p)
    assert lines[-1] == "Result: DONE outcome=SUBMITTED"


def test_replay_full_stage_approved(tmp_path: Path) -> None:
    # Proves: replay_lines prints correct submission narrative and Result: DONE outcome=SUBMITTED.
    p = tmp_path / "full_sub.jsonl"
    events = [
        {"ts": "2026-11-28T12:00:00.000Z", "run_id": "full_sub", "step": 0, "state": "DETECT", "event": "run_started", "tool": None, "args": {"file_name": "f.pdf", "mock_mode": True}, "result_summary": "", "policy": "n/a", "reason": "start", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:01.000Z", "run_id": "full_sub", "step": 1, "state": "SUBMIT", "event": "tool_call", "tool": "submit_switch", "args": {}, "result_summary": "", "policy": "allow", "reason": "submitting", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:02.000Z", "run_id": "full_sub", "step": 1, "state": "DONE", "event": "run_finished", "tool": None, "args": {"final_state": "DONE", "outcome": "SUBMITTED"}, "result_summary": "", "policy": "n/a", "reason": "done", "cost_usd": 0.0},
    ]
    p.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    lines = replay_lines(p)
    assert any("TOOL step=1 submit_switch policy=allow" in line for line in lines)
    assert lines[-1] == "Result: DONE outcome=SUBMITTED"


def test_replay_quarantined_trace(tmp_path: Path) -> None:
    # Proves: replay_lines accurately formats quarantined events and outcome.
    p = tmp_path / "quar.jsonl"
    events = [
        {"ts": "2026-11-28T12:00:00.000Z", "run_id": "quar", "step": 0, "state": "DETECT", "event": "run_started", "tool": None, "args": {"file_name": "bad.pdf", "mock_mode": True}, "result_summary": "", "policy": "n/a", "reason": "start", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:01.000Z", "run_id": "quar", "step": 1, "state": "QUARANTINED", "event": "quarantined", "tool": None, "args": {"code": "INJECTION"}, "result_summary": "", "policy": "n/a", "reason": "injection", "cost_usd": 0.0},
        {"ts": "2026-11-28T12:00:02.000Z", "run_id": "quar", "step": 1, "state": "QUARANTINED", "event": "run_finished", "tool": None, "args": {"final_state": "QUARANTINED", "outcome": "QUARANTINED"}, "result_summary": "", "policy": "n/a", "reason": "injection", "cost_usd": 0.0},
    ]
    p.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")
    lines = replay_lines(p)
    assert "2026-11-28T12:00:01.000Z QUARANTINED INJECTION (injection)" in lines
    assert lines[-1] == "Result: QUARANTINED outcome=QUARANTINED"
