"""Command-line interface for the Renewal Auditor agent."""

from __future__ import annotations

from enum import Enum
import json
from pathlib import Path
import sys
import time

import typer

from agent import __version__
from agent.approvals import ApprovalStore
from agent.config import load_default_config
from agent.errors import ApprovalError
from agent.human_approval import decide, summary_lines
from agent.intake import archive_document, ingest_into_inbox
from agent.models import ApprovalRecord
from agent.orchestrator import run_document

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
def run(
    file: str = typer.Argument(..., help="Path to renewal notice document"),
    stage: Stage = typer.Option(Stage.analysis, "--stage", help="Execution stage (analysis, prepare or full)"),
) -> None:
    """Process a single renewal notice through the audit pipeline."""
    target_path = Path(file)
    if not target_path.is_file():
        print(f"error: file not found: {target_path.name}", file=sys.stderr)
        raise typer.Exit(code=1)

    config = load_default_config()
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
    archive_document(config, inbox_file, result)

    outcome_str = result.outcome.value if hasattr(result.outcome, "value") else (str(result.outcome) if result.outcome else "none")
    reason_code_str = result.reason_code if result.reason_code else "none"
    proposal_str = result.proposal.summary if result.proposal else "none"
    final_state_str = result.final_state.value if hasattr(result.final_state, "value") else str(result.final_state)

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
    else:
        raise typer.Exit(code=1)


@app.command()
def watch(
    once: bool = typer.Option(False, "--once", help="Process pending files once and exit"),
    interval: float = typer.Option(1.0, "--interval", help="Polling interval in seconds"),
    stage: Stage = typer.Option(Stage.analysis, "--stage", help="Execution stage (analysis, prepare or full)"),
) -> None:
    """Watch the inbox directory and process renewal notices as they arrive."""
    config = load_default_config()
    inbox_dir = config.inbox_dir.resolve()
    inbox_dir.mkdir(parents=True, exist_ok=True)

    typer.echo(f"Watching {inbox_dir} (Ctrl+C to stop)")

    try:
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

                result = run_document(config, cand, stage=stage.value)
                archive_document(config, cand, result)
                outcome_str = result.outcome.value if hasattr(result.outcome, "value") else (str(result.outcome) if result.outcome else "none")
                final_state_str = result.final_state.value if hasattr(result.final_state, "value") else str(result.final_state)
                typer.echo(f"{cand.name} -> {final_state_str} ({outcome_str})")

            if once:
                raise typer.Exit(code=0)

            time.sleep(interval)
    except KeyboardInterrupt:
        typer.echo("watch stopped")
        raise typer.Exit(code=0)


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
