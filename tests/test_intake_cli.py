"""Tests for intake and CLI functionality."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agent.cli import app
from agent.config import Config
from agent.errors import DataError
from agent.intake import archive_document, ingest_into_inbox
from agent.models import Proposal, RunResult
from agent.states import State
from scripts.seed_data import seed_catalog, seed_database

runner = CliRunner()


def _setup_cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path, Path, Config]:
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    traces = tmp_path / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    control = tmp_path / "control"
    control.mkdir(parents=True, exist_ok=True)
    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)

    seed_catalog(data / "catalog.json")
    seed_database(data / "history.sqlite")

    monkeypatch.setenv("MOCK_MODE", "true")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("TRACE_DIR", str(traces))
    monkeypatch.setenv("INBOX_DIR", str(inbox))
    monkeypatch.setenv("CONTROL_DIR", str(control))
    monkeypatch.setenv("DATA_DIR", str(data))

    config = Config(
        mock_mode=True,
        llm_provider="mock",
        llm_model="",
        llm_api_key="",
        max_steps_per_run=40,
        max_run_seconds=300,
        max_cost_usd=1.0,
        portal_url="http://127.0.0.1:5055",
        trace_dir=traces,
        inbox_dir=inbox,
        control_dir=control,
        data_dir=data,
    )
    return inbox, traces, control, data, config


def test_ingest_outside_file_copied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: ingest copies an outside file into the inbox and leaves the original untouched
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    outside = tmp_path / "outside" / "sample.pdf"
    outside.parent.mkdir()
    outside.write_bytes(b"%PDF-1.4 test")

    orig_hash = hashlib.sha256(outside.read_bytes()).hexdigest()
    ingested = ingest_into_inbox(config, outside)

    assert ingested.parent.resolve() == inbox.resolve()
    assert ingested.name == "sample.pdf"
    assert ingested.read_bytes() == b"%PDF-1.4 test"
    assert outside.exists()
    assert hashlib.sha256(outside.read_bytes()).hexdigest() == orig_hash


def test_ingest_name_collision_adds_dash_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: ingest with name collision gives -1
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    (inbox / "notice.pdf").write_bytes(b"existing")

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir(parents=True, exist_ok=True)
    outside = outside_dir / "notice.pdf"
    outside.write_bytes(b"new")

    ingested = ingest_into_inbox(config, outside)
    assert ingested.name == "notice-1.pdf"
    assert ingested.read_bytes() == b"new"
    assert (inbox / "notice.pdf").read_bytes() == b"existing"


def test_ingest_inside_inbox_used_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: a file already inside the inbox is used in place without copying
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    inside = inbox / "already_here.pdf"
    inside.write_bytes(b"inbox file")

    ingested = ingest_into_inbox(config, inside)
    assert ingested.resolve() == inside.resolve()


def test_ingest_missing_source_raises_data_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: missing source raises DataError
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    non_existent = tmp_path / "missing.pdf"

    with pytest.raises(DataError, match="file not found: missing.pdf"):
        ingest_into_inbox(config, non_existent)


def test_archive_document_routes_by_final_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: archive moves files to processed, quarantine, and failed according to result
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)

    # PREPARE -> processed
    f1 = inbox / "prep.pdf"
    f1.write_bytes(b"p")
    r1 = RunResult(run_id="run_1", final_state=State.PREPARE, reason="ok", trace_path="t.jsonl", duration_ms=10)
    a1 = archive_document(config, f1, r1)
    assert a1.parent.name == "processed"
    assert not f1.exists()

    # DONE -> processed
    f2 = inbox / "done.pdf"
    f2.write_bytes(b"d")
    r2 = RunResult(run_id="run_2", final_state=State.DONE, outcome="NO_ACTION_NEEDED", reason="ok", trace_path="t.jsonl", duration_ms=10)
    a2 = archive_document(config, f2, r2)
    assert a2.parent.name == "processed"

    # QUARANTINED -> quarantine
    f3 = inbox / "quar.pdf"
    f3.write_bytes(b"q")
    r3 = RunResult(run_id="run_3", final_state=State.QUARANTINED, outcome="QUARANTINED", reason_code="EMPTY_DOCUMENT", reason="empty", trace_path="t.jsonl", duration_ms=10)
    a3 = archive_document(config, f3, r3)
    assert a3.parent.name == "quarantine"

    # FAILED -> failed
    f4 = inbox / "fail.pdf"
    f4.write_bytes(b"f")
    r4 = RunResult(run_id="run_4", final_state=State.FAILED, outcome="FAILED", reason_code="DATA_ERROR", reason="error", trace_path="t.jsonl", duration_ms=10)
    a4 = archive_document(config, f4, r4)
    assert a4.parent.name == "failed"


def test_archive_document_collision_adds_run_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: archive collision adds -<run_id>
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    processed_dir = inbox / "processed"
    processed_dir.mkdir()
    (processed_dir / "notice.pdf").write_bytes(b"already archived")

    f = inbox / "notice.pdf"
    f.write_bytes(b"new to archive")
    r = RunResult(run_id="run_abc123", final_state=State.PREPARE, reason="ok", trace_path="t.jsonl", duration_ms=10)

    archived = archive_document(config, f, r)
    assert archived.name == "notice-run_abc123.pdf"
    assert (processed_dir / "notice.pdf").read_bytes() == b"already archived"
    assert archived.read_bytes() == b"new to archive"


def test_cli_run_price_hike_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: CLI run on price_hike.pdf exits 0 and prints the exact 7 lines
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    src = Path("fixtures/renewals/price_hike.pdf")

    res = runner.invoke(app, ["run", str(src)])
    assert res.exit_code == 0

    lines = [line.strip() for line in res.stdout.strip().splitlines() if line.strip()]
    assert len(lines) == 7

    assert re.match(r"^run_id:\s+run-\d{8}-\d{6}-[0-9a-f]{6}$", lines[0])
    assert lines[1] == "final_state: PREPARE"
    assert lines[2] == "outcome: none"
    assert lines[3] == "reason_code: none"
    assert lines[4] == "reason: ready for the browser step"
    expected_proposal = (
        "Price rises from USD 49.99 to USD 64.99 per month (+30.01%). "
        "Switching to Home Fibre 100 Value (USD 52.99 per month) saves USD 12.00 per month compared with the new price."
    )
    assert lines[5] == f"proposal: {expected_proposal}"

    m_trace = re.match(r"^trace:\s+(.+)$", lines[6])
    assert m_trace is not None
    trace_path = Path(m_trace.group(1).strip())
    assert trace_path.exists()


def test_cli_run_no_change_pdf(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: CLI run on no_change.pdf exits 0 with DONE and NO_ACTION_NEEDED
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    src = Path("fixtures/renewals/no_change.pdf")

    res = runner.invoke(app, ["run", str(src)])
    assert res.exit_code == 0
    assert "final_state: DONE" in res.stdout
    assert "outcome: NO_ACTION_NEEDED" in res.stdout


def test_cli_run_missing_fields_txt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: CLI run on missing_fields.txt exits 2 with MISSING_FIELDS
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    src = Path("fixtures/renewals/missing_fields.txt")

    res = runner.invoke(app, ["run", str(src)])
    assert res.exit_code == 2
    assert "reason_code: MISSING_FIELDS" in res.stdout


def test_cli_run_png_unsupported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: CLI run on PNG exits 2 with UNSUPPORTED_FILE_TYPE
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    src = Path("fixtures/unsupported/price_hike_scan.png")

    res = runner.invoke(app, ["run", str(src)])
    assert res.exit_code == 2
    assert "reason_code: UNSUPPORTED_FILE_TYPE" in res.stdout


def test_cli_run_non_existent_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: CLI run on non-existent file exits 1 with error and creates no trace
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)

    res = runner.invoke(app, ["run", "nope.pdf"])
    assert res.exit_code == 1
    assert "error: file not found: nope.pdf" in res.output

    # No traces created
    trace_files = list(traces.glob("*.jsonl"))
    assert len(trace_files) == 0


def test_cli_watch_once_processes_and_archives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: watch --once over 3 inbox files prints header and 3 lines in name order, second run prints only header, skips dot files
    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)

    # Place 3 files in inbox
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox / "b_price_hike.pdf")
    shutil.copy2("fixtures/renewals/no_change.pdf", inbox / "a_no_change.pdf")
    shutil.copy2("fixtures/renewals/missing_fields.txt", inbox / "c_missing.txt")
    (inbox / ".hidden.txt").write_bytes(b"skip me")

    res = runner.invoke(app, ["watch", "--once"])
    assert res.exit_code == 0

    lines = [line.strip() for line in res.stdout.strip().splitlines() if line.strip()]
    assert len(lines) == 4  # Header + 3 files

    assert lines[0].startswith("Watching ")
    # Check alphabetical ordering: a_no_change, b_price_hike, c_missing
    assert lines[1].startswith("a_no_change.pdf -> DONE (NO_ACTION_NEEDED)")
    assert lines[2].startswith("b_price_hike.pdf -> PREPARE (none)")
    assert lines[3].startswith("c_missing.txt -> QUARANTINED (QUARANTINED)")

    # Dot file should still be in inbox
    assert (inbox / ".hidden.txt").exists()

    # Second watch --once should find 0 files and print only the header
    res2 = runner.invoke(app, ["watch", "--once"])
    assert res2.exit_code == 0
    lines2 = [line.strip() for line in res2.stdout.strip().splitlines() if line.strip()]
    assert len(lines2) == 1
    assert lines2[0].startswith("Watching ")


def test_original_fixtures_byte_identical_after_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Proves: original fixture files remain byte-identical after CLI run operations
    fixtures = [
        Path("fixtures/renewals/price_hike.pdf"),
        Path("fixtures/renewals/no_change.pdf"),
        Path("fixtures/renewals/missing_fields.txt"),
    ]
    hashes_before = {f: hashlib.sha256(f.read_bytes()).hexdigest() for f in fixtures}

    inbox, traces, control, data, config = _setup_cli_env(tmp_path, monkeypatch)
    for f in fixtures:
        runner.invoke(app, ["run", str(f)])

    hashes_after = {f: hashlib.sha256(f.read_bytes()).hexdigest() for f in fixtures}
    assert hashes_before == hashes_after
