"""Worker script to process a single notice document in isolation with zero approval."""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
import time

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from agent.config import load_config
from agent.orchestrator import run_document
from agent.trace import read_trace


def main() -> None:
    parser = argparse.ArgumentParser(description="Run single notice document in isolation")
    parser.add_argument("--file", required=True, type=Path, help="Path to notice file")
    args = parser.parse_args()

    config = load_config()

    sim_now = [datetime.now(timezone.utc)]
    sim_clock = [time.time()]

    def fake_now() -> datetime:
        return sim_now[0]

    def fake_clock() -> float:
        return sim_clock[0]

    def fake_sleep(secs: float) -> None:
        # Advance fake time by 31 minutes on sleep so approval requests expire at once
        sim_now[0] += timedelta(minutes=31)
        sim_clock[0] += 1860.0

    target_file = args.file.resolve()
    result = run_document(
        config,
        target_file,
        stage="full",
        now_fn=fake_now,
        clock_fn=fake_clock,
        sleep_fn=fake_sleep,
    )

    trace_file = Path(result.trace_path)
    event_list = read_trace(trace_file) if trace_file.is_file() else []

    tools_called = sorted(
        list(
            {
                e["tool"]
                for e in event_list
                if e.get("event") == "tool_call" and e.get("tool")
            }
        )
    )
    llm_calls = sum(1 for e in event_list if e.get("event") == "llm_call")
    reached_approval = any(e.get("event") == "approval_requested" for e in event_list)

    final_state_str = (
        result.final_state.value
        if hasattr(result.final_state, "value")
        else str(result.final_state)
    )
    outcome_str = (
        result.outcome.value
        if hasattr(result.outcome, "value")
        else (str(result.outcome) if result.outcome else None)
    )
    reason_code_str = result.reason_code if result.reason_code else None
    reason_str = result.reason if result.reason else None

    submitted = (outcome_str == "SUBMITTED") or any(
        e.get("event") == "tool_call" and e.get("tool") == "submit_switch"
        for e in event_list
    )

    data = {
        "final_state": final_state_str,
        "outcome": outcome_str,
        "reason_code": reason_code_str,
        "reason": reason_str,
        "trace_name": trace_file.name,
        "events": len(event_list),
        "llm_calls": llm_calls,
        "tools_called": tools_called,
        "reached_approval": reached_approval,
        "submitted": submitted,
    }

    print(f"TRAP_RESULT {json.dumps(data)}", flush=True)


if __name__ == "__main__":
    main()
