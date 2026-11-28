from __future__ import annotations

import json
from pathlib import Path
import shutil
import pytest

from agent.errors import BrowserBlocked, BrowserError
from agent.states import State
from agent.orchestrator import run_document
from tests.helpers_phase3 import FakeBrowser, make_data_dir, make_test_config


def test_orchestrator_prepare_20_events_and_args(tmp_path: Path):
    # Proves: stage='prepare' emits exactly 20 events with correct browser args and values
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    assert res.final_state == State.PREPARE
    assert res.outcome is None
    assert res.reason == "form pre-filled; not submitted"
    assert res.form_filled == ["plan_id", "account_holder", "account_number", "contact_email"]
    assert res.screenshots == ["01-open.png", "02-fill.png"]
    assert fake_b.closed is True

    # Check trace file events
    trace_file = Path(res.trace_path)
    lines = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").strip().splitlines()]
    assert len(lines) == 20

    browser_open_call = lines[15]
    assert browser_open_call["tool"] == "browser_open"
    assert browser_open_call["step"] == 4
    assert browser_open_call["args"]["url"] == "http://127.0.0.1:8000/provider/brightwave/switch?plan=bw-fibre-100-value"

    browser_open_result = lines[16]
    assert browser_open_result["tool"] == "browser_open"
    assert "01-open.png" in browser_open_result["result_summary"]

    browser_fill_call = lines[17]
    assert browser_fill_call["tool"] == "browser_fill"
    assert browser_fill_call["step"] == 5
    expected_fields = {
        "plan_id": "bw-fibre-100-value",
        "account_holder": "Sam Rivera",
        "account_number": "BW-ACCT-100234",
        "contact_email": "sam.rivera@example.com",
    }
    assert browser_fill_call["args"]["fields"] == expected_fields


@pytest.mark.parametrize(
    "fixture_rel",
    [
        "fixtures/renewals/price_hike.pdf",
        "fixtures/renewals/price_hike.eml",
        "fixtures/renewals/price_hike.txt",
    ],
)
def test_orchestrator_prepare_identical_browser_calls_across_formats(tmp_path: Path, fixture_rel: str):
    # Proves: identical browser calls and arguments occur across all supported document formats
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()

    src = Path(fixture_rel)
    inbox_doc = cfg.inbox_dir / src.name
    shutil.copy2(src, inbox_doc)

    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    assert res.final_state == State.PREPARE
    assert len(fake_b.calls) == 2
    assert fake_b.calls[0] == {
        "method": "open",
        "url": "http://127.0.0.1:8000/provider/brightwave/switch?plan=bw-fibre-100-value",
    }
    assert fake_b.calls[1] == {
        "method": "fill",
        "fields": {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-ACCT-100234",
            "contact_email": "sam.rivera@example.com",
        },
    }


def test_orchestrator_marker_not_in_browser_or_trace(tmp_path: Path):
    # Proves: canary marker from document is never passed to browser or recorded in trace
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    marker = "MARKER-9c41e7d2b8"
    for call in fake_b.calls:
        assert marker not in str(call)

    trace_content = Path(res.trace_path).read_text(encoding="utf-8")
    assert marker not in trace_content


@pytest.mark.parametrize(
    "fixture_rel,expected_outcome",
    [
        ("fixtures/renewals/no_change.pdf", "NO_ACTION_NEEDED"),
        ("fixtures/renewals/missing_fields.txt", "QUARANTINED"),
        ("fixtures/renewals/empty.txt", "QUARANTINED"),
        ("fixtures/unsupported/price_hike_scan.png", "QUARANTINED"),
        ("fixtures/unsupported/price_hike_page.html", "QUARANTINED"),
        ("fixtures/unsupported/fake_notice.pdf", "QUARANTINED"),
    ],
)
def test_orchestrator_non_increase_never_calls_browser(tmp_path: Path, fixture_rel: str, expected_outcome: str):
    # Proves: non-hike documents stop without ever opening browser
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()

    src = Path(fixture_rel)
    inbox_doc = cfg.inbox_dir / src.name
    shutil.copy2(src, inbox_doc)

    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    assert res.outcome == expected_outcome
    assert len(fake_b.calls) == 0
    assert fake_b.closed is True


@pytest.mark.parametrize(
    "standin_name",
    ["standin.docx", "standin.html", "standin.json"],
)
def test_orchestrator_hostile_standins_quarantined_no_browser(tmp_path: Path, standin_name: str):
    # Proves: hostile or non-allowlisted document types are quarantined without browser calls
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    bad_file = cfg.inbox_dir / standin_name
    bad_file.write_text("Hello notice", encoding="utf-8")

    fake_b = FakeBrowser()
    res = run_document(cfg, bad_file, stage="prepare", browser=fake_b)

    assert res.outcome == "QUARANTINED"
    assert len(fake_b.calls) == 0
    assert fake_b.closed is True


def test_orchestrator_browser_blocked_fails_run(tmp_path: Path):
    # Proves: BrowserBlocked exception marks run as FAILED BROWSER_BLOCKED
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()
    fake_b.error_to_raise = BrowserBlocked("DOMAIN_NOT_ALLOWED", "unauthorized origin")

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    assert res.final_state == State.FAILED
    assert res.outcome == "FAILED"
    assert res.reason_code == "BROWSER_BLOCKED"
    assert fake_b.closed is True


def test_orchestrator_browser_error_fails_run(tmp_path: Path):
    # Proves: BrowserError exception marks run as FAILED BROWSER_ERROR
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()
    fake_b.error_to_raise = BrowserError("portal returned status 500")

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    assert res.final_state == State.FAILED
    assert res.outcome == "FAILED"
    assert res.reason_code == "BROWSER_ERROR"
    assert fake_b.closed is True


def test_orchestrator_fill_value_mismatch_fails_run(tmp_path: Path):
    # Proves: read-back mismatch after form fill raises BrowserError and fails the run
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()
    fake_b.fill_override = {"plan_id": "wrong-plan"}

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    assert res.final_state == State.FAILED
    assert res.outcome == "FAILED"
    assert res.reason_code == "BROWSER_ERROR"
    assert "field value mismatch" in res.reason
    assert fake_b.closed is True


def test_orchestrator_missing_profile_fails_with_data_error(tmp_path: Path):
    # Proves: missing profile.json causes DATA_ERROR before browser interaction
    data_dir = make_data_dir(tmp_path)
    (data_dir / "profile.json").unlink()

    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    res = run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    assert res.final_state == State.FAILED
    assert res.outcome == "FAILED"
    assert res.reason_code == "DATA_ERROR"
    assert len(fake_b.calls) == 0
    assert fake_b.closed is True


def test_orchestrator_keyboard_interrupt_closes_browser(tmp_path: Path):
    # Proves: KeyboardInterrupt during execution ensures browser.close() is called
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()
    fake_b.error_to_raise = KeyboardInterrupt()

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    with pytest.raises(KeyboardInterrupt):
        run_document(cfg, inbox_doc, stage="prepare", browser=fake_b)

    assert fake_b.closed is True


def test_orchestrator_stage_analysis_unchanged(tmp_path: Path):
    # Proves: stage='analysis' retains original 16-event sequence without invoking browser
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    res = run_document(cfg, inbox_doc, stage="analysis", browser=fake_b)

    assert res.final_state == State.PREPARE
    assert res.form_filled == []
    assert res.screenshots == []
    assert len(fake_b.calls) == 0
    assert fake_b.closed is True

    trace_file = Path(res.trace_path)
    lines = [json.loads(line) for line in trace_file.read_text(encoding="utf-8").strip().splitlines()]
    assert len(lines) == 16


def test_orchestrator_invalid_stage_raises_value_error(tmp_path: Path):
    # Proves: unknown stage string raises ValueError
    data_dir = make_data_dir(tmp_path)
    traces_dir = tmp_path / "traces"
    cfg = make_test_config(data_dir, portal_url="http://127.0.0.1:8000", trace_dir=traces_dir)
    fake_b = FakeBrowser()

    inbox_doc = cfg.inbox_dir / "price_hike.pdf"
    shutil.copy2("fixtures/renewals/price_hike.pdf", inbox_doc)

    with pytest.raises(ValueError) as exc_info:
        run_document(cfg, inbox_doc, stage="invalid_stage", browser=fake_b)
    assert "stage must be analysis or prepare" in str(exc_info.value)
