"""Audit trace validator enforcing structural and transition integrity invariants."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from agent.states import ALLOWED_TRANSITIONS, State
from agent.trace import ALLOWED_EVENTS, ALLOWED_POLICIES

EXPECTED_FIELDS = {
    "ts",
    "run_id",
    "step",
    "state",
    "event",
    "tool",
    "args",
    "result_summary",
    "policy",
    "reason",
    "cost_usd",
}


def check_trace(path: str | Path) -> list[str]:
    """Validate a trace JSONL file and return list of exact problem strings."""
    trace_path = Path(path)
    if not trace_path.is_file():
        return [f"file not found: {trace_path}"]

    problems: list[str] = []
    lines = trace_path.read_text(encoding="utf-8").splitlines()
    if not lines:
        return ["first event is not run_started"]

    expected_run_id = trace_path.stem
    records: list[tuple[int, dict[str, Any]]] = []

    # Parse and validate individual line structure
    for idx, raw_line in enumerate(lines, start=1):
        raw_line = raw_line.strip()
        if not raw_line:
            continue

        try:
            record = json.loads(raw_line)
        except Exception:
            problems.append(f"line {idx}: invalid JSON")
            continue

        if not isinstance(record, dict) or set(record.keys()) != EXPECTED_FIELDS:
            problems.append(f"line {idx}: invalid event")
            continue

        if record.get("event") not in ALLOWED_EVENTS:
            problems.append(f"line {idx}: invalid event")
            continue

        if record.get("policy") not in ALLOWED_POLICIES:
            problems.append(f"line {idx}: invalid event")
            continue

        if not isinstance(record.get("step"), int) or not isinstance(record.get("args"), dict):
            problems.append(f"line {idx}: invalid event")
            continue

        if record.get("run_id") != expected_run_id:
            problems.append(f"run_id mismatch at line {idx}")

        records.append((idx, record))

    if not records:
        return problems

    # Check first event
    if records[0][1].get("event") != "run_started":
        problems.append("first event is not run_started")

    # Sequential checks: timestamp, step, state transitions, run_finished
    prev_ts: str | None = None
    prev_step: int | None = None
    seen_run_finished = False

    for idx, record in records:
        ts = record.get("ts", "")
        if prev_ts is not None and ts < prev_ts:
            problems.append(f"line {idx}: timestamp goes backwards")
        prev_ts = ts

        step = record.get("step", 0)
        if prev_step is not None and step < prev_step:
            problems.append(f"line {idx}: step goes backwards")
        prev_step = step

        ev = record.get("event")
        if seen_run_finished:
            problems.append("events after run_finished")
            break

        if ev == "run_finished":
            seen_run_finished = True

        if ev == "state_change":
            args = record.get("args", {})
            from_st = args.get("from")
            to_st = args.get("to")
            try:
                cur_enum = State(from_st)
                to_enum = State(to_st)
                allowed = ALLOWED_TRANSITIONS.get(cur_enum, set())
                if to_enum not in allowed:
                    problems.append(f"line {idx}: illegal transition {from_st} -> {to_st}")
            except Exception:
                problems.append(f"line {idx}: illegal transition {from_st} -> {to_st}")

    # Multiple run_finished check
    run_finished_count = sum(1 for _, r in records if r.get("event") == "run_finished")
    if run_finished_count > 1:
        problems.append("multiple run_finished events")

    # If trace has run_finished, check that every allow tool_call has a matching result
    if run_finished_count >= 1:
        for idx, call_record in records:
            if call_record.get("event") == "tool_call" and call_record.get("policy") == "allow":
                target_tool = call_record.get("tool")
                target_step = call_record.get("step")

                has_result = False
                for later_idx, later_record in records:
                    if later_idx <= idx:
                        continue
                    if later_record.get("event") in ("tool_result", "error", "call_cancelled"):
                        if (
                            later_record.get("tool") == target_tool
                            and later_record.get("step") == target_step
                        ):
                            has_result = True
                            break

                if not has_result:
                    problems.append(f"tool_call at line {idx} has no result")

    return problems
