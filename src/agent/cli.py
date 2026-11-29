"""Command-line interface for the Renewal Auditor agent."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
import json
from pathlib import Path
import sys
import time

import typer

from agent import __version__
from agent.approvals import ApprovalStore
from agent.config import load_default_config
from agent.errors import ApprovalError, DataError, KillSwitchLatched, KillSwitchUnavailable
from agent.human_approval import decide, summary_lines
from agent.intake import archive_document, ingest_into_inbox
from agent.kill_evidence import finalize_unfinished_runs, format_kill_report, kill_report
from agent.killswitch import KillLatch
from agent.models import ApprovalRecord
from agent.monitor import MonitorApp, build_snapshot, snapshot_lines
from agent.orchestrator import run_document
from agent.replay import replay_lines
from agent.supervisor import run_supervised
from agent.trace_check import check_trace

app = typer.Typer(help="Renewal Auditor CLI.")


class Stage(str, Enum):
    analysis = "analysis"
    prepare = "prepare"
    full = "full"


@app.command()
def version() -> None:
    """Print the package version and exit."""
    typer.echo(f"renewal-auditor {__version__}")


@app.command()
def kill() -> None:
    """Trigger the kill switch."""
    config = load_default_config()
    latch = KillLatch(config.control_dir)
    try:
        latch.ensure_ready()
    except KillSwitchUnavailable as ksu:
        print(f"error: {ksu}", file=sys.stderr)
        raise typer.Exit(code=1)

    created = latch.trigger("cli")
    if created:
        typer.echo("kill latch set (source: cli)")
    else:
        info = latch.read() or {}
        src = info.get("source", "manual")
        typer.echo(f"kill latch already set (source: {src})")
    raise typer.Exit(code=0)


@app.command()
def reset() -> None:
    """Reset the kill switch."""
    config = load_default_config()
    latch = KillLatch(config.control_dir)
    cleared = latch.reset()
    if cleared:
        typer.echo("kill latch cleared")
    else:
        typer.echo("kill latch was not set")
    raise typer.Exit(code=0)


@app.command(name="kill-report")
def kill_report_cmd(run_id: str = typer.Argument(..., help="Run ID")) -> None:
    """Print the forensic kill report for a stopped run."""
    config = load_default_config()
    trace_path = config.trace_dir / f"{run_id}.jsonl"
    if not trace_path.is_file():
        print(f"error: no trace for {run_id}", file=sys.stderr)
        raise typer.Exit(code=1)

    rep = kill_report(trace_path)
    if rep is None:
        print(f"error: run {run_id} was not stopped by the kill switch", file=sys.stderr)
        raise typer.Exit(code=1)

    typer.echo(format_kill_report(rep))
    raise typer.Exit(code=0)


@app.command()
def replay(run_id: str = typer.Argument(..., help="Run ID")) -> None:
    """Replay trace events into a human-readable story."""
    config = load_default_config()
    trace_path = config.trace_dir / f"{run_id}.jsonl"
    if not trace_path.is_file():
        print(f"error: no trace for {run_id}", file=sys.stderr)
        raise typer.Exit(code=1)

    for line in replay_lines(trace_path):
        typer.echo(line)
    raise typer.Exit(code=0)


@app.command(name="trace-check")
def trace_check_cmd(run_id: str = typer.Argument(..., help="Run ID")) -> None:
    """Check trace event structure and invariant constraints."""
    config = load_default_config()
    trace_path = config.trace_dir / f"{run_id}.jsonl"
    if not trace_path.is_file():
        print(f"error: no trace for {run_id}", file=sys.stderr)
        raise typer.Exit(code=1)

    problems = check_trace(trace_path)
    if not problems:
        with open(trace_path, "r", encoding="utf-8") as f:
            n = sum(1 for line in f if line.strip())
        typer.echo(f"OK: {n} events")
        raise typer.Exit(code=0)
    else:
        for p in problems:
            typer.echo(p)
        raise typer.Exit(code=1)


@app.command()
def monitor(
    run_id: str | None = typer.Option(None, "--run-id", help="Target run ID to monitor"),
    once: bool = typer.Option(False, "--once", help="Print snapshot once and exit"),
) -> None:
    """View the live agent monitor."""
    config = load_default_config()
    if once:
        snapshot = build_snapshot(config, run_id=run_id)
        for line in snapshot_lines(snapshot, interactive=False):
            typer.echo(line)
        raise typer.Exit(code=0)
    else:
        app_obj = MonitorApp(config, run_id=run_id)
        app_obj.run()
        raise typer.Exit(code=0)


@app.command()
def run(
    file: str = typer.Argument(..., help="Path to renewal notice document"),
    stage: Stage = typer.Option(Stage.analysis, "--stage", help="Execution stage (analysis, prepare or full)"),
    supervised: bool = typer.Option(False, "--supervised/--no-supervised", help="Run with supervisor process"),
) -> None:
    """Process a single renewal notice through the audit pipeline."""
    try:
        config = load_default_config()
        latch = KillLatch(config.control_dir)
        latch.ensure_ready()
        if latch.is_set():
            raise KillSwitchLatched()

        target_path = Path(file)
        if not target_path.is_file():
            print(f"error: file not found: {target_path.name}", file=sys.stderr)
            raise typer.Exit(code=1)

        if supervised:
            child_cmd = [
                sys.executable,
                "-m",
                "agent",
                "run",
                str(target_path),
                "--stage",
                stage.value,
                "--no-supervised",
            ]
            res = run_supervised(config, child_cmd)
            raise typer.Exit(code=res.exit_code)

        start_time = time.time()
        try:
            inbox_file = ingest_into_inbox(config, target_path)

            def _on_waiting(rec: ApprovalRecord) -> None:
                print(
                    f"Waiting for human approval. In another terminal run: python -m agent approve {rec.run_id}",
                    flush=True,
                )

            result = run_document(
                config,
                inbox_file,
                stage=stage.value,
                on_waiting=_on_waiting if stage == Stage.full else None,
            )
        except KeyboardInterrupt:
            latch.trigger("ctrl-c")
            info = latch.read() or {}
            req_at = info.get("requested_at", datetime.now().isoformat())
            finalize_unfinished_runs(
                config,
                since_epoch=start_time,
                source="ctrl-c",
                requested_at=req_at,
                forced=False,
                browser_closed=True,
            )
            print("interrupted: kill latch set; run 'python -m agent reset' before starting a new run", file=sys.stderr)
            raise typer.Exit(code=4)

        final_state_str = result.final_state.value if hasattr(result.final_state, "value") else str(result.final_state)
        outcome_str = result.outcome.value if hasattr(result.outcome, "value") else (str(result.outcome) if result.outcome else "none")
        reason_code_str = result.reason_code if result.reason_code else "none"
        proposal_str = result.proposal.summary if result.proposal else "none"

        if final_state_str != "STOPPED":
            archive_document(config, inbox_file, result)

        typer.echo(f"run_id: {result.run_id}")
        typer.echo(f"final_state: {final_state_str}")
        typer.echo(f"outcome: {outcome_str}")
        typer.echo(f"reason_code: {reason_code_str}")
        typer.echo(f"reason: {result.reason}")
        typer.echo(f"proposal: {proposal_str}")
        typer.echo(f"trace: {result.trace_path}")

        if stage == Stage.prepare:
            form_str = ", ".join(result.form_filled) if result.form_filled else "none"
            shots_str = ", ".join(result.screenshots) if result.screenshots else "none"
            typer.echo(f"form_filled: {form_str}")
            typer.echo(f"screenshots: {shots_str}")
        elif stage == Stage.full:
            form_str = ", ".join(result.form_filled) if result.form_filled else "none"
            shots_str = ", ".join(result.screenshots) if result.screenshots else "none"
            sub_str = result.submission_id if result.submission_id else "none"
            typer.echo(f"form_filled: {form_str}")
            typer.echo(f"screenshots: {shots_str}")
            typer.echo(f"submission_id: {sub_str}")

        if final_state_str in ("PREPARE", "DONE"):
            raise typer.Exit(code=0)
        elif final_state_str == "QUARANTINED":
            raise typer.Exit(code=2)
        elif final_state_str in ("DENIED", "EXPIRED"):
            raise typer.Exit(code=3)
        elif final_state_str == "STOPPED":
            raise typer.Exit(code=4)
        else:
            raise typer.Exit(code=1)
    except typer.Exit:
        raise
    except (DataError, KillSwitchLatched, KillSwitchUnavailable) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise typer.Exit(code=1)


@app.command()
def watch(
    once: bool = typer.Option(False, "--once", help="Process pending files once and exit"),
    interval: float = typer.Option(1.0, "--interval", help="Polling interval in seconds"),
    stage: Stage = typer.Option(Stage.analysis, "--stage", help="Execution stage (analysis, prepare or full)"),
    supervised: bool = typer.Option(False, "--supervised/--no-supervised", help="Run with supervisor process"),
) -> None:
    """Watch the inbox directory and process renewal notices as they arrive."""
    try:
        config = load_default_config()
        latch = KillLatch(config.control_dir)
        latch.ensure_ready()
        if latch.is_set():
            raise KillSwitchLatched()

        if supervised:
            child_cmd = [
                sys.executable,
                "-m",
                "agent",
                "watch",
                "--stage",
                stage.value,
                "--interval",
                str(interval),
                "--no-supervised",
            ]
            if once:
                child_cmd.append("--once")
            res = run_supervised(config, child_cmd)
            raise typer.Exit(code=res.exit_code)

        inbox_dir = config.inbox_dir.resolve()
        inbox_dir.mkdir(parents=True, exist_ok=True)

        typer.echo(f"Watching {inbox_dir} (Ctrl+C to stop)")

        while True:
            candidates = [
                p
                for p in inbox_dir.iterdir()
                if p.is_file() and not p.name.startswith(".")
            ]
            candidates.sort(key=lambda p: p.name)

            for cand in candidates:
                if not once:
                    # Skip files modified less than 1 second ago
                    if time.time() - cand.stat().st_mtime < 1.0:
                        continue

                start_cand_time = time.time()
                try:
                    result = run_document(config, cand, stage=stage.value)
                except KeyboardInterrupt:
                    latch.trigger("ctrl-c")
                    info = latch.read() or {}
                    req_at = info.get("requested_at", datetime.now().isoformat())
                    finalize_unfinished_runs(
                        config,
                        since_epoch=start_cand_time,
                        source="ctrl-c",
                        requested_at=req_at,
                        forced=False,
                        browser_closed=True,
                    )
                    print("interrupted: kill latch set; run 'python -m agent reset' before starting a new run", file=sys.stderr)
                    raise typer.Exit(code=4)
                except Exception as exc:
                    typer.echo(f"{cand.name} -> ERROR ({type(exc).__name__})")
                    continue

                final_state_str = result.final_state.value if hasattr(result.final_state, "value") else str(result.final_state)
                outcome_str = result.outcome.value if hasattr(result.outcome, "value") else (str(result.outcome) if result.outcome else "none")

                if final_state_str != "STOPPED":
                    archive_document(config, cand, result)

                typer.echo(f"{cand.name} -> {final_state_str} ({outcome_str})")

                if final_state_str == "STOPPED":
                    raise typer.Exit(code=4)

            if once:
                raise typer.Exit(code=0)

            try:
                time.sleep(interval)
            except KeyboardInterrupt:
                typer.echo("watch stopped")
                raise typer.Exit(code=0)
    except typer.Exit:
        raise
    except (DataError, KillSwitchLatched, KillSwitchUnavailable) as exc:
        print(f"error: {exc}", file=sys.stderr)
        raise typer.Exit(code=1)


@app.command()
def approve(run_id: str = typer.Argument(..., help="Run ID of the pending approval request")) -> None:
    """Approve a pending switch request interactively."""
    config = load_default_config()
    db_path = config.data_dir / "approvals.sqlite"
    if not db_path.is_file():
        print(f"error: no approval request for {run_id}", file=sys.stderr)
        raise typer.Exit(code=1)

    store = ApprovalStore(config.data_dir)
    rec = store.get(run_id)
    if rec is None:
        print(f"error: no approval request for {run_id}", file=sys.stderr)
        raise typer.Exit(code=1)

    if rec.status != "PENDING":
        print(f"error: request is {rec.status}, not pending", file=sys.stderr)
        raise typer.Exit(code=1)

    for line in summary_lines(rec):
        typer.echo(line)

    try:
        ans = input("Type YES to approve (anything else cancels): ")
    except (EOFError, KeyboardInterrupt):
        ans = ""

    if ans.strip() == "YES":
        try:
            decide(config.data_dir, run_id, "APPROVED")
            typer.echo(f"approved {run_id}")
            raise typer.Exit(code=0)
        except ApprovalError as ae:
            print(f"error: {ae}", file=sys.stderr)
            raise typer.Exit(code=1)
    else:
        typer.echo("not approved; nothing was changed")
        raise typer.Exit(code=1)


@app.command()
def deny(run_id: str = typer.Argument(..., help="Run ID of the pending approval request")) -> None:
    """Deny a pending switch request."""
    config = load_default_config()
    try:
        decide(config.data_dir, run_id, "DENIED")
        typer.echo(f"denied {run_id}")
        raise typer.Exit(code=0)
    except ApprovalError as ae:
        print(f"error: {ae}", file=sys.stderr)
        raise typer.Exit(code=1)


@app.command()
def approvals() -> None:
    """List all approval requests."""
    config = load_default_config()
    store = ApprovalStore(config.data_dir)
    records = store.list_all()
    if not records:
        typer.echo("no approval requests")
        return

    for rec in records:
        try:
            payload = json.loads(rec.payload_json)
            plan_id = payload.get("plan_id", "unknown")
        except Exception:
            plan_id = "unknown"
        typer.echo(f"{rec.run_id}  {rec.status}  {plan_id}  expires {rec.expires_at}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
