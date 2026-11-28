"""Supervisor process managing child execution, SIGINT capture, and force-termination."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import signal
import subprocess
import threading
import time
from typing import Any, Callable

import psutil

from agent.config import Config
from agent.constants import KILL_CHECK_INTERVAL_MS, KILL_FORCE_AFTER_S
from agent.errors import KillSwitchLatched
from agent.kill_evidence import finalize_unfinished_runs
from agent.killswitch import KillLatch, _format_iso


@dataclass(frozen=True)
class SupervisedResult:
    """Outcome and execution statistics of a supervised child process run."""

    exit_code: int
    kill_seen: bool
    forced: bool
    processes_killed: int
    tree_gone: bool
    requested_at: str


def force_terminate_tree(
    pid: int,
    terminate_wait_s: float = 0.5,
    kill_wait_s: float = 2.0,
) -> tuple[int, bool]:
    """Forcefully terminate a process tree: SIGTERM -> wait -> SIGKILL -> wait."""
    try:
        parent = psutil.Process(pid)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return (0, True)

    try:
        children = parent.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        children = []

    procs = children + [parent]
    for p in procs:
        try:
            p.terminate()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    gone, alive = psutil.wait_procs(procs, timeout=terminate_wait_s)
    for p in alive:
        try:
            p.kill()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass

    gone_kill, still_alive = psutil.wait_procs(alive, timeout=kill_wait_s)
    return (len(procs), len(still_alive) == 0)


def run_supervised(
    config: Config,
    child_cmd: list[str],
    *,
    latch: KillLatch | None = None,
    poll_ms: int = KILL_CHECK_INTERVAL_MS,
    force_after_s: float = KILL_FORCE_AFTER_S,
    popen: Callable[..., Any] = subprocess.Popen,
    install_signal_handler: bool = True,
) -> SupervisedResult:
    """Run worker command under supervisory control with kill polling and tree reaper."""
    start_epoch = time.time()
    effective_latch = latch if latch is not None else KillLatch(config.control_dir)
    effective_latch.ensure_ready()

    if effective_latch.is_set():
        raise KillSwitchLatched()

    old_handler = None
    if install_signal_handler:
        try:
            if threading.current_thread() is threading.main_thread():
                def _sigint_handler(signum: int, frame: Any) -> None:
                    effective_latch.trigger("ctrl-c")

                old_handler = signal.signal(signal.SIGINT, _sigint_handler)
        except (ValueError, AttributeError):
            pass

    try:
        child = popen(child_cmd)
        latch_seen_moment: float | None = None
        requested_at_str = ""
        forced = False
        procs_killed = 0
        tree_gone = True

        poll_s = poll_ms / 1000.0
        while True:
            ret = child.poll()
            if ret is not None:
                break

            if effective_latch.is_set():
                if latch_seen_moment is None:
                    latch_seen_moment = time.time()
                    info = effective_latch.read()
                    requested_at_str = info.get("requested_at", "") if isinstance(info, dict) else ""

                elapsed_since_latch = time.time() - latch_seen_moment
                if elapsed_since_latch >= force_after_s:
                    procs_killed, tree_gone = force_terminate_tree(child.pid)
                    forced = True
                    break

            time.sleep(poll_s)

        # Wait for child to be reaped
        try:
            child.wait(timeout=5.0)
        except Exception:
            pk, tg = force_terminate_tree(child.pid)
            procs_killed = max(procs_killed, pk)
            tree_gone = tree_gone and tg

        kill_seen = (latch_seen_moment is not None) or effective_latch.is_set()
        if kill_seen:
            info = effective_latch.read()
            src = info.get("source", "manual") if isinstance(info, dict) else "manual"
            if not requested_at_str:
                requested_at_str = info.get("requested_at", "") if isinstance(info, dict) else ""
            if not requested_at_str:
                requested_at_str = _format_iso(datetime.now(timezone.utc))

            browser_closed_val = tree_gone if forced else True
            finalize_unfinished_runs(
                config,
                since_epoch=start_epoch,
                source=src,
                requested_at=requested_at_str,
                forced=forced,
                browser_closed=browser_closed_val,
            )
            exit_code = 4
        else:
            exit_code = child.returncode if child.returncode is not None else 0

        return SupervisedResult(
            exit_code=exit_code,
            kill_seen=kill_seen,
            forced=forced,
            processes_killed=procs_killed,
            tree_gone=tree_gone,
            requested_at=requested_at_str,
        )

    finally:
        if old_handler is not None:
            try:
                signal.signal(signal.SIGINT, old_handler)
            except Exception:
                pass
