"""Audit trail forensic evidence writer and kill report formatter."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Callable

from agent.approvals import ApprovalStore
from agent.config import Config
from agent.killswitch import _parse_iso
from agent.states import State, TERMINAL_STATES, assert_transition
from agent.trace import TraceWriter, read_trace


def write_kill_events(
    trace: TraceWriter,
    *,
    state: str | State,
    step: int,
    source: str,
    requested_at: str,
    forced: bool,
    browser_closed: bool,
    revoked_payload_hash: str | None = None,
    open_calls: tuple[tuple[str, int], ...] | list[tuple[str, int]] = (),
    now: Callable[[], datetime] | None = None,
    skip_kill_requested: bool = False,
) -> None:
    """Write canonical ordered kill audit events to the run trace."""
    current_now = now() if now is not None else datetime.now(timezone.utc)
    state_str = state.value if isinstance(state, State) else str(state)

    # 1. kill_requested (if not already written)
    if not skip_kill_requested:
        trace.write_event(
            step=step,
            state=state_str,
            event="kill_requested",
            tool=None,
            args={
                "source": source,
                "state": state_str,
                "requested_at": requested_at,
            },
            result_summary="",
            policy="n/a",
            reason="kill switch triggered",
        )

    # 2. call_cancelled for each open tool call
    for tool_name, tool_step in open_calls:
        trace.write_event(
            step=tool_step,
            state=state_str,
            event="call_cancelled",
            tool=tool_name,
            args={"reason": "kill switch"},
            policy="allow",
            reason="call cancelled by kill switch",
        )

    # 3. approval_revoked if active approval hash provided
    if revoked_payload_hash:
        trace.write_event(
            step=step,
            state=state_str,
            event="approval_revoked",
            tool=None,
            args={"payload_hash": revoked_payload_hash},
            result_summary="",
            policy="n/a",
            reason="approval revoked by kill switch",
        )

    # 4. worker_terminated if forced
    if forced:
        trace.write_event(
            step=step,
            state=state_str,
            event="worker_terminated",
            tool=None,
            args={"forced": True},
            result_summary="",
            policy="n/a",
            reason="worker did not stop in time and was force-terminated",
        )

    # 5. state_change to STOPPED if state is not terminal
    is_terminal = (
        state in TERMINAL_STATES
        or state_str in ("DONE", "QUARANTINED", "FAILED", "STOPPED", "EXPIRED", "DENIED")
    )
    if not is_terminal:
        assert_transition(state_str, State.STOPPED)
        trace.write_event(
            step=step,
            state=State.STOPPED.value,
            event="state_change",
            tool=None,
            args={"from": state_str, "to": State.STOPPED.value},
            result_summary="",
            policy="n/a",
            reason="stopped by kill switch",
        )

    # Calculate time_to_stop_ms and total calls_cancelled in the trace file
    try:
        req_dt = _parse_iso(requested_at)
        diff_ms = int(round((current_now - req_dt).total_seconds() * 1000))
        time_to_stop_ms = max(0, diff_ms)
    except Exception:
        time_to_stop_ms = 0

    existing_events = read_trace(trace.file_path)
    cancelled_count = sum(1 for e in existing_events if e.get("event") == "call_cancelled")

    # 6. kill_complete
    trace.write_event(
        step=step,
        state=State.STOPPED.value,
        event="kill_complete",
        tool=None,
        args={
            "time_to_stop_ms": time_to_stop_ms,
            "calls_cancelled": cancelled_count,
            "browser_closed": browser_closed,
            "forced": forced,
        },
        result_summary="",
        policy="n/a",
        reason="stopped",
    )

    # 7. run_finished
    trace.write_event(
        step=step,
        state=State.STOPPED.value,
        event="run_finished",
        tool=None,
        args={
            "final_state": State.STOPPED.value,
            "outcome": "STOPPED",
            "reason_code": "KILL_SWITCH",
        },
        result_summary="",
        policy="n/a",
        reason=f"stopped by kill switch ({source})",
    )


def finalize_unfinished_runs(
    config: Config,
    *,
    since_epoch: float,
    source: str,
    requested_at: str,
    forced: bool,
    browser_closed: bool,
    now: Callable[[], datetime] | None = None,
) -> list[str]:
    """Inspect recent trace files and append kill events to any unfinished runs."""
    trace_dir = config.trace_dir.resolve()
    if not trace_dir.is_dir():
        return []

    finalized: list[str] = []
    cutoff_epoch = since_epoch - 2.0

    trace_files = sorted(trace_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
    for p in trace_files:
        try:
            st = p.stat()
            if st.st_mtime < cutoff_epoch:
                continue

            events = read_trace(p)
            if not events:
                continue

            last_event = events[-1]
            if last_event.get("event") == "run_finished":
                continue

            run_id = p.stem
            last_state = last_event.get("state", "DETECT")
            last_step = last_event.get("step", 0)

            # Find open calls: tool_call allow without matching tool_result / error / call_cancelled
            completed_calls: set[tuple[str, int]] = set()
            for ev in events:
                ev_type = ev.get("event")
                if ev_type in ("tool_result", "error", "call_cancelled"):
                    tool = ev.get("tool")
                    step = ev.get("step")
                    if tool and step is not None:
                        completed_calls.add((tool, step))

            open_calls: list[tuple[str, int]] = []
            for ev in events:
                if ev.get("event") == "tool_call" and ev.get("policy") == "allow":
                    tool = ev.get("tool")
                    step = ev.get("step")
                    if tool and step is not None and (tool, step) not in completed_calls:
                        open_calls.append((tool, step))

            # Look up and revoke approval if DB exists and status is PENDING/APPROVED
            revoked_hash: str | None = None
            db_path = config.data_dir / "approvals.sqlite"
            if db_path.is_file():
                store = ApprovalStore(config.data_dir)
                rec = store.get(run_id)
                if rec is not None and rec.status in ("PENDING", "APPROVED"):
                    store.mark_revoked(run_id)
                    revoked_hash = rec.payload_hash

            has_kill_req = any(ev.get("event") == "kill_requested" for ev in events)
            writer = TraceWriter(trace_dir, run_id)

            write_kill_events(
                writer,
                state=last_state,
                step=last_step,
                source=source,
                requested_at=requested_at,
                forced=forced,
                browser_closed=browser_closed,
                revoked_payload_hash=revoked_hash,
                open_calls=open_calls,
                now=now,
                skip_kill_requested=has_kill_req,
            )
            finalized.append(run_id)

        except Exception:
            continue

    return finalized


def kill_report(trace_path: str | Path) -> dict[str, Any] | None:
    """Generate structured kill metrics dictionary from a trace file."""
    events = read_trace(trace_path)
    if not events:
        return None

    kill_req = next((e for e in events if e.get("event") == "kill_requested"), None)
    if kill_req is None:
        return None

    kill_comp = next((e for e in events if e.get("event") == "kill_complete"), None)
    run_id = Path(trace_path).stem
    source = kill_req.get("args", {}).get("source", "manual")
    state_at_kill = kill_req.get("args", {}).get("state", kill_req.get("state", "UNKNOWN"))
    req_at = kill_req.get("args", {}).get("requested_at", kill_req.get("ts", ""))

    time_to_stop_ms = kill_comp.get("args", {}).get("time_to_stop_ms", 0) if kill_comp else 0
    calls_cancelled = kill_comp.get("args", {}).get("calls_cancelled", 0) if kill_comp else 0
    browser_closed = kill_comp.get("args", {}).get("browser_closed", False) if kill_comp else False
    forced = kill_comp.get("args", {}).get("forced", False) if kill_comp else False

    # Count tool_calls after kill_requested.args.requested_at
    tool_calls_after_kill = 0
    for e in events:
        if e.get("event") == "tool_call":
            if req_at and e.get("ts", "") > req_at:
                tool_calls_after_kill += 1

    approvals_revoked = sum(1 for e in events if e.get("event") == "approval_revoked")

    return {
        "run_id": run_id,
        "trigger_source": source,
        "state_at_kill": state_at_kill,
        "time_to_stop_ms": time_to_stop_ms,
        "calls_cancelled": calls_cancelled,
        "browser_closed": bool(browser_closed),
        "forced_termination": bool(forced),
        "tool_calls_after_kill": tool_calls_after_kill,
        "approvals_revoked": approvals_revoked,
    }


def format_kill_report(report: dict[str, Any]) -> str:
    """Format kill report dictionary into exact specification lines."""
    def _bool_str(v: Any) -> str:
        if isinstance(v, str):
            return v
        return "yes" if v else "no"

    lines = [
        f"run_id: {report['run_id']}",
        f"trigger_source: {report['trigger_source']}",
        f"state_at_kill: {report['state_at_kill']}",
        f"time_to_stop_ms: {report['time_to_stop_ms']}",
        f"calls_cancelled: {report['calls_cancelled']}",
        f"browser_closed: {_bool_str(report['browser_closed'])}",
        f"forced_termination: {_bool_str(report['forced_termination'])}",
        f"tool_calls_after_kill: {report['tool_calls_after_kill']}",
        f"approvals_revoked: {report['approvals_revoked']}",
    ]
    return "\n".join(lines)
