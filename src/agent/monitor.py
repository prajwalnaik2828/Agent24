"""Live terminal monitor for Renewal Auditor."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any, Callable

from agent.config import Config
from agent.killswitch import KillLatch


def build_snapshot(config: Config, run_id: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Build a monitor state snapshot from trace files, approvals db and kill latch."""
    trace_dir = config.trace_dir
    target_file: Path | None = None

    if run_id is not None:
        cand = trace_dir / f"{run_id}.jsonl"
        if cand.is_file():
            target_file = cand
    else:
        if trace_dir.is_dir():
            candidates = [p for p in trace_dir.glob("*.jsonl") if p.is_file()]
            if candidates:
                candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                target_file = candidates[0]

    events: list[dict[str, Any]] = []
    if target_file and target_file.is_file():
        actual_run_id = target_file.stem
        try:
            with open(target_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if line:
                        events.append(json.loads(line))
        except Exception:
            events = []
    else:
        actual_run_id = run_id if run_id is not None else "none"

    if events:
        last_ev = events[-1]
        state = last_ev.get("state") or "-"
        last_step = last_ev.get("step", 0)
        cost_sum = sum(float(ev.get("cost_usd", 0.0)) for ev in events)

        try:
            t0 = datetime.fromisoformat(events[0].get("ts", "").replace("Z", "+00:00"))
            t1 = datetime.fromisoformat(events[-1].get("ts", "").replace("Z", "+00:00"))
            elapsed = int(abs((t1 - t0).total_seconds()))
        except Exception:
            elapsed = 0

        last_tool = "none"
        last_tool_policy = "-"
        for ev in reversed(events):
            if ev.get("tool"):
                last_tool = ev["tool"]
                last_tool_policy = ev.get("policy") or "-"
                break

        last_decision_pol = "none"
        last_decision_reason = "none"
        for ev in reversed(events):
            if ev.get("event") == "tool_call":
                last_decision_pol = ev.get("policy") or "none"
                last_decision_reason = ev.get("reason") or "none"
                break
        last_decision = f"{last_decision_pol} - {last_decision_reason}"
        recent_events = events[-8:]
    else:
        state = "-"
        last_step = 0
        cost_sum = 0.0
        elapsed = 0
        last_tool = "none"
        last_tool_policy = "-"
        last_decision = "none - none"
        recent_events = []

    latch = KillLatch(config.control_dir)
    if latch.is_set():
        info = latch.read() or {"source": "manual", "requested_at": "unknown"}
        latch_status = f"SET (source: {info.get('source', 'manual')}, at {info.get('requested_at', 'unknown')})"
    else:
        latch_status = "clear"

    pending_count = 0
    approvals_db = config.data_dir / "approvals.sqlite"
    if approvals_db.is_file():
        conn = None
        try:
            conn = sqlite3.connect(str(approvals_db))
            cur = conn.cursor()
            cur.execute("SELECT count(*) FROM approvals WHERE status = 'PENDING'")
            row = cur.fetchone()
            if row:
                pending_count = row[0]
        except Exception:
            pending_count = 0
        finally:
            if conn:
                conn.close()

    return {
        "latch_status": latch_status,
        "run_id": actual_run_id,
        "state": state,
        "step": last_step,
        "max_steps": config.max_steps_per_run,
        "elapsed": elapsed,
        "cost": cost_sum,
        "last_tool": last_tool,
        "last_tool_policy": last_tool_policy,
        "last_decision": last_decision,
        "pending_approvals": pending_count,
        "recent_events": recent_events,
    }


def snapshot_lines(snapshot: dict[str, Any], interactive: bool = True) -> list[str]:
    """Format snapshot data into standard monitor lines."""
    lines = [
        "Renewal Auditor monitor",
        f"kill latch: {snapshot['latch_status']}",
        f"run: {snapshot['run_id']}",
        f"state: {snapshot['state']}",
        f"step: {snapshot['step']}   steps budget: {snapshot['step']}/{snapshot['max_steps']}",
        f"elapsed: {snapshot['elapsed']}s   cost: ${snapshot['cost']:.2f}",
        f"last tool: {snapshot['last_tool']} ({snapshot['last_tool_policy']})",
        f"last decision: {snapshot['last_decision']}",
        f"pending approvals: {snapshot['pending_approvals']}",
        "recent events:",
    ]

    for ev in snapshot.get("recent_events", []):
        ts = ev.get("ts", "")
        event = ev.get("event", "")
        tool = ev.get("tool") or "-"
        st = ev.get("state") or "-"
        reason = ev.get("reason", "")
        lines.append(f"  {ts} {event} {tool} {st} {reason}")

    if interactive:
        lines.append("[k] kill  [q] quit")

    return lines


class WindowsKeyReader:
    """Read single keys non-blockingly on Windows using msvcrt."""

    def read_key(self, timeout_s: float) -> str | None:
        import msvcrt

        t_end = time.time() + timeout_s
        while time.time() < t_end:
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                return ch
            time.sleep(0.02)
        return None


class UnixKeyReader:
    """Read single keys non-blockingly on Unix using select and cbreak mode."""

    def read_key(self, timeout_s: float) -> str | None:
        import select
        import termios
        import tty

        if not sys.stdin.isatty():
            return None
        fd = sys.stdin.fileno()
        old_settings = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            rlist, _, _ = select.select([sys.stdin], [], [], timeout_s)
            if rlist:
                return sys.stdin.read(1)
            return None
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def read_key_windows(timeout_s: float) -> str | None:
    return WindowsKeyReader().read_key(timeout_s)


def read_key_unix(timeout_s: float) -> str | None:
    return UnixKeyReader().read_key(timeout_s)


class MonitorApp:
    """Live monitor terminal application with kill trigger capability."""

    def __init__(
        self,
        config: Config,
        run_id: str | None = None,
        key_source: Any | None = None,
        out: Any | None = None,
        refresh_s: float = 0.25,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.config = config
        self.run_id = run_id
        self.key_source = key_source
        self.out = out or sys.stdout
        self.refresh_s = refresh_s
        self.sleep = sleep

        if self.key_source is None:
            if sys.platform == "win32":
                self.key_source = WindowsKeyReader()
            else:
                self.key_source = UnixKeyReader()

    def run(self, max_iterations: int | None = None) -> None:
        iterations = 0
        kill_triggered = False

        is_interactive_term = hasattr(self.out, "isatty") and self.out.isatty()
        live = None
        if is_interactive_term:
            try:
                from rich.live import Live
                live = Live(auto_refresh=False, console=None)
                live.start()
            except Exception:
                live = None

        try:
            while True:
                iterations += 1
                key = None
                if self.key_source:
                    key = self.key_source.read_key(self.refresh_s)

                if key in ("k", "K"):
                    KillLatch(self.config.control_dir).trigger("monitor")
                    kill_triggered = True
                elif key in ("q", "Q"):
                    break

                snapshot = build_snapshot(self.config, run_id=self.run_id)
                lines = snapshot_lines(snapshot, interactive=True)
                if kill_triggered:
                    lines.append("KILL TRIGGERED")

                text_content = "\n".join(lines)
                if live is not None:
                    from rich.text import Text
                    live.update(Text(text_content), refresh=True)
                else:
                    print(text_content, file=self.out, flush=True)

                if max_iterations is not None and iterations >= max_iterations:
                    break
        finally:
            if live is not None:
                live.stop()
