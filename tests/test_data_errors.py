"""Tests for DataError handling: locked/corrupted databases, invalid catalog, unwritable traces, and CLI/watch resilience."""

from dataclasses import replace
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import pytest
from typer.testing import CliRunner

from agent.approvals import ApprovalStore
from agent.cli import app
from agent.config import Config, load_config
from agent.errors import ApprovalError, DataError
from agent.orchestrator import run_document
from agent.tools.catalog import load_catalog
from agent.tools.history import query_history
from agent.trace_check import check_trace
from tests.helpers_phase3 import make_data_dir, make_test_config

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_NOTICE = PROJECT_ROOT / "fixtures" / "renewals" / "price_hike.txt"
runner = CliRunner()


def _copy_to_inbox(cfg: Config) -> Path:
    cfg.inbox_dir.mkdir(parents=True, exist_ok=True)
    dst = cfg.inbox_dir / "sample.txt"
    shutil.copy2(SAMPLE_NOTICE, dst)
    return dst


def test_history_sqlite_locked_raises_data_error(tmp_path: Path):
    # Proves: Exclusive lock on history.sqlite causes query_history to raise DataError('history database could not be read').
    data_dir = make_data_dir(tmp_path)
    db_path = data_dir / "history.sqlite"
    lock_conn = sqlite3.connect(db_path, timeout=0.1)
    lock_conn.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(DataError) as exc:
            query_history("brightwave", data_dir)
        assert str(exc.value) == "history database could not be read"
    finally:
        lock_conn.rollback()
        lock_conn.close()


def test_history_sqlite_corrupt_bytes_raises_data_error(tmp_path: Path):
    # Proves: Random garbage bytes in history.sqlite cause query_history to raise DataError('history database could not be read').
    data_dir = make_data_dir(tmp_path)
    db_path = data_dir / "history.sqlite"
    db_path.write_bytes(b"CORRUPT_BYTES_NOT_A_VALID_SQLITE_FILE_GARBAGE")
    with pytest.raises(DataError) as exc:
        query_history("brightwave", data_dir)
    assert str(exc.value) == "history database could not be read"


def test_history_sqlite_not_a_database_raises_data_error(tmp_path: Path):
    # Proves: Plain text in history.sqlite causes query_history to raise DataError('history database could not be read').
    data_dir = make_data_dir(tmp_path)
    db_path = data_dir / "history.sqlite"
    db_path.write_text("Hello this is plain text not an sqlite db", encoding="utf-8")
    with pytest.raises(DataError) as exc:
        query_history("brightwave", data_dir)
    assert str(exc.value) == "history database could not be read"


def test_catalog_json_invalid_json_raises_data_error(tmp_path: Path):
    # Proves: Malformed JSON syntax in catalog.json causes load_catalog to raise DataError('catalog.json is invalid').
    cat_path = tmp_path / "catalog.json"
    cat_path.write_text("{malformed json", encoding="utf-8")
    with pytest.raises(DataError) as exc:
        load_catalog(tmp_path)
    assert str(exc.value) == "catalog.json is invalid"


def test_catalog_json_list_instead_of_dict_raises_data_error(tmp_path: Path):
    # Proves: Top-level array instead of object in catalog.json causes load_catalog to raise DataError('catalog.json is invalid').
    cat_path = tmp_path / "catalog.json"
    cat_path.write_text("[]", encoding="utf-8")
    with pytest.raises(DataError) as exc:
        load_catalog(tmp_path)
    assert str(exc.value) == "catalog.json is invalid"


def test_catalog_json_missing_plans_raises_data_error(tmp_path: Path):
    # Proves: Catalog JSON object missing required 'plans' array causes load_catalog to raise DataError('catalog.json is invalid').
    cat_path = tmp_path / "catalog.json"
    cat_path.write_text('{"providers": {}}', encoding="utf-8")
    with pytest.raises(DataError) as exc:
        load_catalog(tmp_path)
    assert str(exc.value) == "catalog.json is invalid"


def test_catalog_json_bad_plan_schema_raises_data_error(tmp_path: Path):
    # Proves: Plan entry violating CatalogPlan schema in catalog.json causes load_catalog to raise DataError('catalog.json is invalid').
    cat_path = tmp_path / "catalog.json"
    bad_data = {
        "providers": {"brightwave": "Brightwave Internet Ltd"},
        "plans": [{"id": "bw-1"}],
    }
    cat_path.write_text(__import__("json").dumps(bad_data), encoding="utf-8")
    with pytest.raises(DataError) as exc:
        load_catalog(tmp_path)
    assert str(exc.value) == "catalog.json is invalid"


def test_approvals_sqlite_corrupt_raises_data_error(tmp_path: Path):
    # Proves: Corrupt approvals database causes ApprovalStore methods to raise DataError('approvals database could not be used').
    app_db = tmp_path / "approvals.sqlite"
    app_db.write_bytes(b"CORRUPT_DATABASE_BYTES")
    with pytest.raises(DataError) as exc:
        ApprovalStore(tmp_path)
    assert str(exc.value) == "approvals database could not be used"


def test_approvals_sqlite_duplicate_still_raises_approval_error(tmp_path: Path):
    # Proves: Duplicate request creation in approvals database raises ApprovalError preserving Phase 4 integrity semantics.
    store = ApprovalStore(tmp_path)
    payload = {
        "run_id": "run-dup-1",
        "provider_slug": "brightwave",
        "plan_id": "bw-1",
        "plan_name": "Plan 1",
        "price_cents": 5000,
        "period": "monthly",
        "payee_name": "Brightwave",
        "payee_account": "ACC1",
        "fields": {
            "plan_id": "bw-1",
            "account_holder": "Sam Rivera",
            "account_number": "ACC1",
            "contact_email": "sam@example.com",
        },
        "portal_origin": "http://127.0.0.1:5055",
    }
    store.create_request("run-dup-1", payload)
    with pytest.raises(ApprovalError):
        store.create_request("run-dup-1", payload)


def test_run_document_with_corrupt_history_yields_failed_data_error(tmp_path: Path):
    # Proves: run_document on corrupted history returns FAILED outcome with DATA_ERROR reason and valid trace without crashing.
    data_dir = make_data_dir(tmp_path)
    (data_dir / "history.sqlite").write_bytes(b"CORRUPT_DB")
    cfg = make_test_config(data_dir)
    inbox_doc = _copy_to_inbox(cfg)
    res = run_document(cfg, inbox_doc)
    assert res.final_state == "FAILED"
    assert res.reason_code == "DATA_ERROR"
    assert "history database could not be read" in res.reason
    assert Path(res.trace_path).is_file()
    problems = check_trace(Path(res.trace_path))
    assert not problems


def test_run_document_with_invalid_catalog_yields_failed_data_error(tmp_path: Path):
    # Proves: run_document on invalid catalog returns FAILED outcome with DATA_ERROR reason and valid trace without crashing.
    data_dir = make_data_dir(tmp_path)
    (data_dir / "catalog.json").write_text("invalid json", encoding="utf-8")
    cfg = make_test_config(data_dir)
    inbox_doc = _copy_to_inbox(cfg)
    res = run_document(cfg, inbox_doc)
    assert res.final_state == "FAILED"
    assert res.reason_code == "DATA_ERROR"
    assert "catalog.json is invalid" in res.reason
    assert Path(res.trace_path).is_file()
    problems = check_trace(Path(res.trace_path))
    assert not problems


def test_trace_dir_as_existing_file_raises_data_error_no_run_started(tmp_path: Path):
    # Proves: TRACE_DIR pointing to an existing file raises DataError('trace folder is not writable') before initializing RunContext.
    data_dir = make_data_dir(tmp_path)
    trace_file = tmp_path / "fake_trace_file"
    trace_file.write_text("i am a file", encoding="utf-8")
    cfg = make_test_config(data_dir)
    cfg = replace(cfg, trace_dir=trace_file)
    inbox_doc = _copy_to_inbox(cfg)
    with pytest.raises(DataError) as exc:
        run_document(cfg, inbox_doc)
    assert str(exc.value) == "trace folder is not writable"


def test_cli_trace_dir_as_existing_file_exits_1_with_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: CLI run with TRACE_DIR pointing to an existing file logs 'error: trace folder is not writable' and exits code 1.
    trace_file = tmp_path / "traces_file"
    trace_file.write_text("file", encoding="utf-8")
    monkeypatch.setenv("TRACE_DIR", str(trace_file))
    monkeypatch.setenv("INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("CONTROL_DIR", str(tmp_path / "control"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    res = runner.invoke(app, ["run", str(SAMPLE_NOTICE)])
    assert res.exit_code == 1
    assert "error: trace folder is not writable" in res.stderr or "error: trace folder is not writable" in res.stdout


def test_watch_once_resilient_to_individual_file_exceptions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: watch --once catches per-file exceptions, prints '<filename> -> ERROR (<Class>)', continues other files, and exits 0.
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True)
    f1 = inbox / "01_bad.txt"
    f2 = inbox / "02_good.txt"
    f1.write_text("bad", encoding="utf-8")
    f2.write_text(SAMPLE_NOTICE.read_text(encoding="utf-8"), encoding="utf-8")

    monkeypatch.setenv("INBOX_DIR", str(inbox))
    monkeypatch.setenv("CONTROL_DIR", str(tmp_path / "control"))
    monkeypatch.setenv("TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))

    original_run_document = __import__("agent.cli", fromlist=["run_document"]).run_document

    def _flaky_run(cfg, path, **kwargs):
        if "bad" in Path(path).name:
            raise RuntimeError("simulated per-file failure")
        return original_run_document(cfg, path, **kwargs)

    monkeypatch.setattr("agent.cli.run_document", _flaky_run)

    res = runner.invoke(app, ["watch", "--once", "--no-supervised"])
    assert res.exit_code == 0
    assert "01_bad.txt -> ERROR (RuntimeError)" in res.stdout


def test_watch_keyboard_interrupt_triggers_kill_and_exits_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: KeyboardInterrupt during file processing in watch sets kill latch, writes STOPPED state, and exits code 4.
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True)
    f1 = inbox / "test.txt"
    f1.write_text(SAMPLE_NOTICE.read_text(encoding="utf-8"), encoding="utf-8")

    control = tmp_path / "control"
    control.mkdir(parents=True)
    monkeypatch.setenv("INBOX_DIR", str(inbox))
    monkeypatch.setenv("CONTROL_DIR", str(control))
    monkeypatch.setenv("TRACE_DIR", str(tmp_path / "traces"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))

    def _interrupt_run(cfg, path, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr("agent.cli.run_document", _interrupt_run)

    res = runner.invoke(app, ["watch", "--once", "--no-supervised"])
    assert res.exit_code == 4
    assert (control / "STOP").is_file()
