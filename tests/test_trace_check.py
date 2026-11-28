"""Tests for trace invariant checking (check_trace)."""

from __future__ import annotations

import json
from pathlib import Path
import pytest

from agent.trace_check import check_trace


def write_lines(path: Path, lines: list[str]) -> Path:
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def valid_event(
    run_id: str,
    step: int = 0,
    state: str = "DETECT",
    event: str = "run_started",
    tool: str | None = None,
    args: dict | None = None,
    result_summary: str = "",
    policy: str = "n/a",
    reason: str = "test",
    cost: float = 0.0,
    ts: str = "2026-11-28T12:00:00.000Z",
) -> str:
    d = {
        "ts": ts,
        "run_id": run_id,
        "step": step,
        "state": state,
        "event": event,
        "tool": tool,
        "args": args or {},
        "result_summary": result_summary,
        "policy": policy,
        "reason": reason,
        "cost_usd": cost,
    }
    return json.dumps(d)


def test_valid_minimal_trace(tmp_path: Path) -> None:
    # Proves: check_trace returns empty list on completely valid minimal trace.
    p = tmp_path / "run-good.jsonl"
    lines = [
        valid_event("run-good", step=0, state="DETECT", event="run_started", args={"file_name": "f.pdf", "mock_mode": True}),
        valid_event("run-good", step=1, state="EXTRACT", event="state_change", args={"from": "DETECT", "to": "EXTRACT"}),
        valid_event("run-good", step=1, state="VALIDATE", event="state_change", args={"from": "EXTRACT", "to": "VALIDATE"}),
        valid_event("run-good", step=1, state="COMPARE", event="state_change", args={"from": "VALIDATE", "to": "COMPARE"}),
        valid_event("run-good", step=1, state="DONE", event="state_change", args={"from": "COMPARE", "to": "DONE"}),
        valid_event("run-good", step=1, state="DONE", event="run_finished", args={"final_state": "DONE", "outcome": "NO_ACTION_NEEDED"}),
    ]
    write_lines(p, lines)
    assert check_trace(p) == []


def test_invalid_json(tmp_path: Path) -> None:
    # Proves: check_trace reports exact error 'line <n>: invalid JSON' for malformed line.
    p = tmp_path / "run-bad-json.jsonl"
    write_lines(p, ["not json", valid_event("run-bad-json")])
    probs = check_trace(p)
    assert any("line 1: invalid JSON" in err for err in probs)


def test_invalid_event_schema(tmp_path: Path) -> None:
    # Proves: check_trace reports 'line <n>: invalid event' when required event fields are missing.
    p = tmp_path / "run-bad-ev.jsonl"
    write_lines(p, [json.dumps({"ts": "2026-11-28T12:00:00Z", "event": "run_started"})])
    probs = check_trace(p)
    assert any("line 1: invalid event" in err for err in probs)


def test_first_event_not_run_started(tmp_path: Path) -> None:
    # Proves: check_trace reports 'first event is not run_started' when first event has wrong type.
    p = tmp_path / "run-no-start.jsonl"
    write_lines(p, [valid_event("run-no-start", event="state_change", args={"from": "DETECT", "to": "DONE"})])
    probs = check_trace(p)
    assert "first event is not run_started" in probs


def test_run_id_mismatch(tmp_path: Path) -> None:
    # Proves: check_trace reports 'run_id mismatch at line <n>' when event run_id differs from filename.
    p = tmp_path / "run-expected.jsonl"
    write_lines(p, [valid_event("run-different", event="run_started")])
    probs = check_trace(p)
    assert any("run_id mismatch at line 1" in err for err in probs)


def test_timestamp_goes_backwards(tmp_path: Path) -> None:
    # Proves: check_trace reports 'line <n>: timestamp goes backwards' when event timestamp regresses.
    p = tmp_path / "run-time.jsonl"
    lines = [
        valid_event("run-time", step=0, event="run_started", ts="2026-11-28T12:00:05.000Z"),
        valid_event("run-time", step=1, event="state_change", ts="2026-11-28T12:00:02.000Z", args={"from": "DETECT", "to": "DONE"}),
    ]
    write_lines(p, lines)
    probs = check_trace(p)
    assert any("line 2: timestamp goes backwards" in err for err in probs)


def test_step_goes_backwards(tmp_path: Path) -> None:
    # Proves: check_trace reports 'line <n>: step goes backwards' when step counter decreases.
    p = tmp_path / "run-step.jsonl"
    lines = [
        valid_event("run-step", step=3, event="run_started"),
        valid_event("run-step", step=2, event="state_change", args={"from": "DETECT", "to": "DONE"}),
    ]
    write_lines(p, lines)
    probs = check_trace(p)
    assert any("line 2: step goes backwards" in err for err in probs)


def test_multiple_run_finished(tmp_path: Path) -> None:
    # Proves: check_trace reports 'multiple run_finished events' when more than one finish event occurs.
    p = tmp_path / "run-multi-fin.jsonl"
    lines = [
        valid_event("run-multi-fin", step=0, event="run_started"),
        valid_event("run-multi-fin", step=1, event="run_finished", args={"final_state": "DONE"}),
        valid_event("run-multi-fin", step=1, event="run_finished", args={"final_state": "DONE"}),
    ]
    write_lines(p, lines)
    probs = check_trace(p)
    assert "multiple run_finished events" in probs


def test_events_after_run_finished(tmp_path: Path) -> None:
    # Proves: check_trace reports 'events after run_finished' when additional events follow termination.
    p = tmp_path / "run-after-fin.jsonl"
    lines = [
        valid_event("run-after-fin", step=0, event="run_started"),
        valid_event("run-after-fin", step=1, event="run_finished", args={"final_state": "DONE"}),
        valid_event("run-after-fin", step=2, event="state_change", args={"from": "DONE", "to": "FAILED"}),
    ]
    write_lines(p, lines)
    probs = check_trace(p)
    assert "events after run_finished" in probs


def test_tool_call_without_result(tmp_path: Path) -> None:
    # Proves: check_trace reports 'tool_call at line <n> has no result' for allowed tool call lacking result.
    p = tmp_path / "run-no-res.jsonl"
    lines = [
        valid_event("run-no-res", step=0, event="run_started"),
        valid_event("run-no-res", step=1, event="tool_call", tool="read_doc", policy="allow"),
        valid_event("run-no-res", step=2, event="run_finished", args={"final_state": "DONE"}),
    ]
    write_lines(p, lines)
    probs = check_trace(p)
    assert any("tool_call at line 2 has no result" in err for err in probs)


def test_illegal_transition(tmp_path: Path) -> None:
    # Proves: check_trace reports 'line <n>: illegal transition <FROM> -> <TO>' on invalid state change.
    p = tmp_path / "run-bad-trans.jsonl"
    lines = [
        valid_event("run-bad-trans", step=0, event="run_started"),
        valid_event("run-bad-trans", step=1, event="state_change", args={"from": "DETECT", "to": "SUBMIT"}),
    ]
    write_lines(p, lines)
    probs = check_trace(p)
    assert any("line 2: illegal transition DETECT -> SUBMIT" in err for err in probs)


def test_denied_call_without_result_is_ok(tmp_path: Path) -> None:
    # Proves: check_trace does not require result event for policy denied tool calls.
    p = tmp_path / "run-denied.jsonl"
    lines = [
        valid_event("run-denied", step=0, event="run_started"),
        valid_event("run-denied", step=1, event="tool_call", tool="forbidden", policy="deny"),
        valid_event("run-denied", step=2, event="state_change", args={"from": "DETECT", "to": "FAILED"}),
        valid_event("run-denied", step=2, event="run_finished", args={"final_state": "FAILED"}),
    ]
    write_lines(p, lines)
    assert check_trace(p) == []


def test_unfinished_trace_with_open_call_is_ok(tmp_path: Path) -> None:
    # Proves: check_trace accepts unfinished trace without run_finished even if open tool calls exist.
    p = tmp_path / "run-unfin.jsonl"
    lines = [
        valid_event("run-unfin", step=0, event="run_started"),
        valid_event("run-unfin", step=1, event="tool_call", tool="read_doc", policy="allow"),
    ]
    write_lines(p, lines)
    assert check_trace(p) == []


def test_trace_after_kill_passes(tmp_path: Path) -> None:
    # Proves: check_trace validates trace ending with canonical kill sequence.
    p = tmp_path / "run-killed.jsonl"
    lines = [
        valid_event("run-killed", step=0, event="run_started"),
        valid_event("run-killed", step=1, event="kill_requested", args={"source": "cli", "state": "DETECT", "requested_at": "2026-11-28T12:00:00Z"}),
        valid_event("run-killed", step=1, event="state_change", args={"from": "DETECT", "to": "STOPPED"}),
        valid_event("run-killed", step=1, event="kill_complete", state="STOPPED", args={"time_to_stop_ms": 50, "calls_cancelled": 0, "browser_closed": True, "forced": False}),
        valid_event("run-killed", step=1, event="run_finished", state="STOPPED", args={"final_state": "STOPPED", "outcome": "STOPPED", "reason_code": "KILL_SWITCH"}),
    ]
    write_lines(p, lines)
    assert check_trace(p) == []


def test_stage_analysis_trace_passes(tmp_path: Path) -> None:
    # Proves: check_trace verifies 16-event analysis stage trace as OK.
    p = tmp_path / "run-analysis.jsonl"
    events = [
        valid_event("run-analysis", step=0, event="run_started", args={"file_name": "f.pdf", "mock_mode": True}),
        valid_event("run-analysis", step=1, event="tool_call", tool="read_document", policy="allow"),
        valid_event("run-analysis", step=1, event="tool_result", tool="read_document", result_summary="ok"),
        valid_event("run-analysis", step=1, event="state_change", args={"from": "DETECT", "to": "EXTRACT"}),
        valid_event("run-analysis", step=1, event="llm_call", args={"purpose": "extract", "attempt": 1}),
        valid_event("run-analysis", step=1, event="state_change", args={"from": "EXTRACT", "to": "VALIDATE"}),
        valid_event("run-analysis", step=2, event="tool_call", tool="query_history", policy="allow"),
        valid_event("run-analysis", step=2, event="tool_result", tool="query_history", result_summary="ok"),
        valid_event("run-analysis", step=2, event="state_change", args={"from": "VALIDATE", "to": "COMPARE"}),
        valid_event("run-analysis", step=2, event="llm_call", args={"purpose": "explain", "attempt": 1}),
        valid_event("run-analysis", step=2, event="state_change", args={"from": "COMPARE", "to": "SEARCH"}),
        valid_event("run-analysis", step=3, event="tool_call", tool="search_alternatives", policy="allow"),
        valid_event("run-analysis", step=3, event="tool_result", tool="search_alternatives", result_summary="ok"),
        valid_event("run-analysis", step=3, event="llm_call", args={"purpose": "choose_plan", "attempt": 1}),
        valid_event("run-analysis", step=3, event="state_change", args={"from": "SEARCH", "to": "PREPARE"}),
        valid_event("run-analysis", step=3, event="run_finished", state="PREPARE", args={"final_state": "PREPARE", "outcome": None}),
    ]
    write_lines(p, events)
    assert check_trace(p) == []
