from __future__ import annotations

import json
from pathlib import Path
import shutil
import urllib.request
import pytest
from typer.testing import CliRunner

from agent.cli import app
from tests.helpers_phase3 import find_free_port, make_data_dir, start_portal, stop_portal

runner = CliRunner()
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _setup_phase3_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, portal_url: str) -> tuple[Path, Path, Path, Path]:
    inbox = tmp_path / "inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    traces = tmp_path / "traces"
    traces.mkdir(parents=True, exist_ok=True)
    control = tmp_path / "control"
    control.mkdir(parents=True, exist_ok=True)
    data = make_data_dir(tmp_path)

    monkeypatch.setenv("MOCK_MODE", "true")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("TRACE_DIR", str(traces))
    monkeypatch.setenv("INBOX_DIR", str(inbox))
    monkeypatch.setenv("CONTROL_DIR", str(control))
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.setenv("PORTAL_URL", portal_url)
    monkeypatch.setenv("BROWSER_HEADLESS", "true")

    return inbox, traces, control, data


def test_cli_run_stage_prepare_real_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: CLI run with --stage prepare exits 0, prints 9 lines, writes screenshots, leaves submissions empty
    data_dir = make_data_dir(tmp_path)
    portal_proc, portal_url = start_portal(data_dir)

    try:
        inbox, traces, control, data = _setup_phase3_env(tmp_path, monkeypatch, portal_url)
        pdf_path = Path("fixtures/renewals/price_hike.pdf").resolve()

        result = runner.invoke(app, ["run", str(pdf_path), "--stage", "prepare"])
        assert result.exit_code == 0, f"CLI failed: {result.output}"

        output_lines = [line.strip() for line in result.output.strip().splitlines() if line.strip()]
        assert len(output_lines) == 9

        prefix_map = {line.split(":", 1)[0].strip(): line.split(":", 1)[1].strip() for line in output_lines}
        assert prefix_map["final_state"] == "PREPARE"
        assert prefix_map["outcome"] == "none"
        assert prefix_map["reason"] == "form pre-filled; not submitted"
        assert prefix_map["form_filled"] == "plan_id, account_holder, account_number, contact_email"
        assert prefix_map["screenshots"] == "01-open.png, 02-fill.png"
        assert "Home Fibre 100 Value" in prefix_map["proposal"]

        # Check screenshots exist in run artifacts directory
        run_id = prefix_map["run_id"]
        run_artifacts_dir = traces / f"{run_id}.artifacts"
        shot1 = run_artifacts_dir / "01-open.png"
        shot2 = run_artifacts_dir / "02-fill.png"
        assert shot1.is_file()
        assert shot1.read_bytes().startswith(PNG_SIGNATURE)
        assert shot2.is_file()
        assert shot2.read_bytes().startswith(PNG_SIGNATURE)

        # Check mock portal submissions endpoint remains empty
        with urllib.request.urlopen(f"{portal_url}/submissions", timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            assert data.get("submissions") == []

    finally:
        stop_portal(portal_proc)


def test_cli_watch_stage_prepare_real_browser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: CLI watch --once with --stage prepare processes inbox file and sets up form
    data_dir = make_data_dir(tmp_path)
    portal_proc, portal_url = start_portal(data_dir)

    try:
        inbox, traces, control, data = _setup_phase3_env(tmp_path, monkeypatch, portal_url)
        src_pdf = Path("fixtures/renewals/price_hike.pdf").resolve()
        shutil.copy2(src_pdf, inbox / "price_hike.pdf")

        result = runner.invoke(app, ["watch", "--once", "--stage", "prepare"])
        assert result.exit_code == 0, f"CLI watch failed: {result.output}"

        # Verify file was processed and moved to processed
        assert not (inbox / "price_hike.pdf").exists()
        processed_files = list((inbox / "processed").glob("*price_hike*"))
        assert len(processed_files) >= 1

    finally:
        stop_portal(portal_proc)


def test_cli_run_invalid_stage_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: CLI rejects unrecognized --stage value with exit code 2
    _setup_phase3_env(tmp_path, monkeypatch, "http://127.0.0.1:8000")
    result = runner.invoke(app, ["run", "fixtures/renewals/price_hike.pdf", "--stage", "nope"])
    assert result.exit_code != 0


def test_cli_run_default_analysis_prints_7_lines(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: CLI run without --stage defaults to analysis and prints exactly 7 lines
    _setup_phase3_env(tmp_path, monkeypatch, "http://127.0.0.1:8000")
    pdf_path = Path("fixtures/renewals/price_hike.pdf").resolve()
    result = runner.invoke(app, ["run", str(pdf_path)])
    assert result.exit_code == 0

    output_lines = [line.strip() for line in result.output.strip().splitlines() if line.strip()]
    assert len(output_lines) == 7
    keys = [line.split(":", 1)[0].strip() for line in output_lines]
    assert "form_filled" not in keys
    assert "screenshots" not in keys


def test_cli_run_prepare_portal_stopped_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Proves: CLI run --stage prepare exits 1 with BROWSER_ERROR when portal is unreachable
    free_port = find_free_port()
    unreachable_url = f"http://127.0.0.1:{free_port}"
    _setup_phase3_env(tmp_path, monkeypatch, unreachable_url)

    pdf_path = Path("fixtures/renewals/price_hike.pdf").resolve()
    result = runner.invoke(app, ["run", str(pdf_path), "--stage", "prepare"])
    assert result.exit_code == 1

    output_lines = [line.strip() for line in result.output.strip().splitlines() if line.strip()]
    prefix_map = {line.split(":", 1)[0].strip(): line.split(":", 1)[1].strip() for line in output_lines}
    assert prefix_map["final_state"] == "FAILED"
    assert prefix_map["reason_code"] == "BROWSER_ERROR"
