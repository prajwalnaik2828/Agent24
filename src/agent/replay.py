"""Trace replay module for Renewal Auditor."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def replay_lines(path: str | Path) -> list[str]:
    """Replay trace events into formatted narrative lines.
    
    Uses the trace file ALONE.
    """
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"trace file not found: {p}")

    lines: list[str] = []
    last_run_finished: dict[str, Any] | None = None

    with open(p, "r", encoding="utf-8") as f:
        for raw_line in f:
            raw_line = raw_line.strip()
            if not raw_line:
                continue
            ev = json.loads(raw_line)
            ts = ev.get("ts", "")
            event = ev.get("event", "")
            tool = ev.get("tool")
            args = ev.get("args") or {}
            result_summary = ev.get("result_summary", "")
            policy = ev.get("policy", "")
            reason = ev.get("reason", "")
            step = ev.get("step", 0)

            if event == "run_started":
                file_name = args.get("file_name", "")
                mock_mode = "true" if args.get("mock_mode") else "false"
                lines.append(f"{ts} RUN STARTED file={file_name} mock_mode={mock_mode}")

            elif event == "state_change":
                from_state = args.get("from", "")
                to_state = args.get("to", "")
                lines.append(f"{ts} STATE {from_state} -> {to_state} ({reason})")

            elif event == "tool_call":
                lines.append(f"{ts} TOOL step={step} {tool} policy={policy} ({reason})")

            elif event == "tool_result":
                res_str = f" {result_summary}" if result_summary else ""
                lines.append(f"{ts} RESULT step={step} {tool}{res_str}")

            elif event == "llm_call":
                purpose = args.get("purpose", "")
                attempt = args.get("attempt", "")
                res_str = f" {result_summary}" if result_summary else ""
                lines.append(f"{ts} LLM {purpose} attempt={attempt} ({reason}){res_str}")

            elif event in ("approval_requested", "approval_granted", "approval_denied", "approval_revoked"):
                action = event.replace("approval_", "")
                lines.append(f"{ts} APPROVAL {action} ({reason})")

            elif event == "quarantined":
                code = args.get("code", "")
                lines.append(f"{ts} QUARANTINED {code} ({reason})")

            elif event == "retry":
                purpose = args.get("purpose", "")
                attempt = args.get("attempt", "")
                lines.append(f"{ts} RETRY {purpose} attempt={attempt} ({reason})")

            elif event == "error":
                tool_str = tool if tool else "-"
                res_str = f" {result_summary}" if result_summary else ""
                lines.append(f"{ts} ERROR {tool_str} ({reason}){res_str}")

            elif event == "kill_requested":
                source = args.get("source", "")
                state = args.get("state", "")
                lines.append(f"{ts} KILL REQUESTED source={source} state={state}")

            elif event == "call_cancelled":
                lines.append(f"{ts} KILL CANCELLED {tool} step={step}")

            elif event == "worker_terminated":
                forced_str = "yes" if args.get("forced") else "no"
                lines.append(f"{ts} KILL WORKER TERMINATED forced={forced_str}")

            elif event == "kill_complete":
                time_to_stop = args.get("time_to_stop_ms", 0)
                lines.append(f"{ts} KILL COMPLETE time_to_stop_ms={time_to_stop}")

            elif event == "run_finished":
                last_run_finished = args
                final_state = args.get("final_state", "")
                outcome = args.get("outcome") if args.get("outcome") else "none"
                lines.append(f"{ts} RUN FINISHED state={final_state} outcome={outcome} ({reason})")

    if last_run_finished is not None:
        final_state = last_run_finished.get("final_state", "")
        outcome = last_run_finished.get("outcome") if last_run_finished.get("outcome") else "none"
        lines.append(f"Result: {final_state} outcome={outcome}")
    else:
        lines.append("Result: UNFINISHED")

    return lines
