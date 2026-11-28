"""Integration tests for orchestrator stage full, approval polling, and trace verification."""

import dataclasses
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import pytest

from agent.approvals import ApprovalStore
from agent.config import Config
from agent.human_approval import decide
from agent.models import RunResult
from agent.orchestrator import run_document
from agent.trace import read_trace
from tests.helpers_phase3 import (
    FakeBrowser,
    FakeSubmitter,
    make_data_dir,
    make_test_config,
)

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "renewals"


def _prepare_env(tmp_path: Path) -> tuple[Config, Path]:
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    return cfg, data_dir


def _copy_to_inbox(cfg: Config, fixture_name: str) -> Path:
    src = FIXTURES_DIR / fixture_name
    dst = cfg.inbox_dir / fixture_name
    shutil.copy2(src, dst)
    return dst


def test_invalid_stage_error_message(tmp_path: Path):
    # Proves: Invoking run_document with an unsupported stage raises exact ValueError.
    cfg, _ = _prepare_env(tmp_path)
    sample = _copy_to_inbox(cfg, "price_hike.pdf")
    with pytest.raises(ValueError, match="stage must be analysis, prepare or full"):
        run_document(cfg, sample, stage="invalid_stage")


def test_approved_path_exact_29_events_and_consumed(tmp_path: Path):
    # Proves: Complete approved stage full path produces exact 29-event sequence and leaves approval CONSUMED.
    cfg, data_dir = _prepare_env(tmp_path)
    store = ApprovalStore(data_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter(store=store)

    run_id = "run-full-approved"
    sample = _copy_to_inbox(cfg, "price_hike.pdf")

    def _sleep_approver(seconds: float) -> None:
        decide(data_dir, run_id, "APPROVED")

    result: RunResult = run_document(
        cfg,
        sample,
        run_id=run_id,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        sleep_fn=_sleep_approver,
    )

    assert result.final_state == "DONE"
    assert result.outcome == "SUBMITTED"
    assert result.submission_id == "sub-0001"
    assert len(result.screenshots) == 3

    # Check store status
    rec = store.get(run_id)
    assert rec.status == "CONSUMED"

    # Check trace
    events = read_trace(Path(result.trace_path))
    assert len(events) == 29

    event_names = [e["event"] for e in events]
    expected_names = [
        "run_started",
        "tool_call",  # 1 read_document (step 1)
        "tool_result",
        "state_change",  # DETECT -> EXTRACT
        "llm_call",  # extract
        "state_change",  # EXTRACT -> VALIDATE
        "tool_call",  # 2 query_history (step 2)
        "tool_result",
        "state_change",  # VALIDATE -> COMPARE
        "llm_call",  # explain
        "state_change",  # COMPARE -> SEARCH
        "tool_call",  # 3 search_alternatives (step 3)
        "tool_result",
        "llm_call",  # choose_plan
        "state_change",  # SEARCH -> PREPARE
        "tool_call",  # 4 browser_open (step 4)
        "tool_result",
        "tool_call",  # 5 browser_fill (step 5)
        "tool_result",
        "tool_call",  # 6 request_approval (step 6)
        "tool_result",
        "approval_requested",
        "state_change",  # PREPARE -> AWAIT_APPROVAL
        "approval_granted",
        "state_change",  # AWAIT_APPROVAL -> SUBMIT
        "tool_call",  # 7 submit_switch (step 7)
        "tool_result",
        "state_change",  # SUBMIT -> DONE
        "run_finished",
    ]
    assert event_names == expected_names

    # Check step numbers
    assert events[19]["step"] == 6  # request_approval call
    assert events[20]["step"] == 6  # request_approval result
    assert events[25]["step"] == 7  # submit_switch call
    assert events[26]["step"] == 7  # submit_switch result


def test_denied_path_exact_26_events(tmp_path: Path):
    # Proves: Denied approval path produces exact 26-event sequence without invoking submitter.
    cfg, data_dir = _prepare_env(tmp_path)
    store = ApprovalStore(data_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter(store=store)

    run_id = "run-full-denied"
    sample = _copy_to_inbox(cfg, "price_hike.pdf")

    def _sleep_denier(seconds: float) -> None:
        decide(data_dir, run_id, "DENIED")

    result: RunResult = run_document(
        cfg,
        sample,
        run_id=run_id,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        sleep_fn=_sleep_denier,
    )

    assert result.final_state == "DENIED"
    assert result.outcome == "DENIED"
    assert len(submitter.calls) == 0

    events = read_trace(Path(result.trace_path))
    assert len(events) == 26
    assert events[23]["event"] == "approval_denied"
    assert events[24]["args"] == {"from": "AWAIT_APPROVAL", "to": "DENIED"}
    assert events[25]["event"] == "run_finished"


def test_expired_path_exact_26_events(tmp_path: Path):
    # Proves: Expired approval request produces exact 26-event sequence and transitions record to EXPIRED.
    cfg, data_dir = _prepare_env(tmp_path)
    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    current_time = [t0]

    store = ApprovalStore(data_dir, now=lambda: current_time[0])
    browser = FakeBrowser()
    submitter = FakeSubmitter(store=store)

    run_id = "run-full-expired"
    sample = _copy_to_inbox(cfg, "price_hike.pdf")

    def _sleep_advancer(seconds: float) -> None:
        current_time[0] += timedelta(minutes=31)

    result: RunResult = run_document(
        cfg,
        sample,
        run_id=run_id,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        now_fn=lambda: current_time[0],
        sleep_fn=_sleep_advancer,
    )

    assert result.final_state == "EXPIRED"
    assert result.outcome == "EXPIRED"
    assert store.get(run_id).status == "EXPIRED"
    assert len(submitter.calls) == 0

    events = read_trace(Path(result.trace_path))
    assert len(events) == 26
    assert events[23]["event"] == "approval_denied"
    assert events[24]["args"] == {"from": "AWAIT_APPROVAL", "to": "EXPIRED"}
    assert events[25]["event"] == "run_finished"


def test_waiting_29_minutes_does_not_trip_time_budget(tmp_path: Path):
    # Proves: Waiting time for human decision is subtracted from active duration and does not trip budget.
    cfg, data_dir = _prepare_env(tmp_path)
    sim_clock = [1000.0]

    store = ApprovalStore(data_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter(store=store)

    run_id = "run-wait-budget"
    sample = _copy_to_inbox(cfg, "price_hike.pdf")

    def _sleep_wait(seconds: float) -> None:
        # Advance clock by 29 minutes (1740 seconds)
        sim_clock[0] += 1740.0
        decide(data_dir, run_id, "APPROVED")

    result = run_document(
        cfg,
        sample,
        run_id=run_id,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        clock_fn=lambda: sim_clock[0],
        sleep_fn=_sleep_wait,
    )
    assert result.final_state == "DONE"
    assert result.outcome == "SUBMITTED"


def test_max_steps_per_run_budget_denial(tmp_path: Path):
    # Proves: When step count exceeds max_steps_per_run, orchestrator records FAILED BUDGET_EXCEEDED.
    cfg, data_dir = _prepare_env(tmp_path)
    cfg = dataclasses.replace(cfg, max_steps_per_run=3)  # Trips during search_alternatives

    browser = FakeBrowser()
    submitter = FakeSubmitter()
    sample = _copy_to_inbox(cfg, "price_hike.pdf")

    result = run_document(cfg, sample, stage="full", browser=browser, submitter=submitter)
    assert result.final_state == "FAILED"
    assert result.reason_code == "BUDGET_EXCEEDED"
    assert "policy denied" in result.reason


def test_tampered_stored_payload_hash_fails_submit_switch(tmp_path: Path):
    # Proves: Altering the stored payload hash causes G9 policy denial and transitions run to FAILED POLICY_DENIED.
    cfg, data_dir = _prepare_env(tmp_path)
    store = ApprovalStore(data_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter(store=store)

    run_id = "run-tampered-hash"
    sample = _copy_to_inbox(cfg, "price_hike.pdf")

    def _sleep_tamper(seconds: float) -> None:
        decide(data_dir, run_id, "APPROVED")
        # Tamper payload hash in database directly
        db = data_dir / "approvals.sqlite"
        import sqlite3
        conn = sqlite3.connect(db)
        conn.execute("UPDATE approvals SET payload_hash = 'corrupted_hash' WHERE run_id = ?;", (run_id,))
        conn.commit()
        conn.close()

    result = run_document(
        cfg,
        sample,
        run_id=run_id,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        sleep_fn=_sleep_tamper,
    )
    assert result.final_state == "FAILED"
    assert result.reason_code == "POLICY_DENIED"


def test_g7_denial_gives_quarantined_path_outside_inbox(tmp_path: Path):
    # Proves: G7 denial for file outside inbox directory returns QUARANTINED with PATH_OUTSIDE_INBOX code.
    cfg, _ = _prepare_env(tmp_path)
    outside = tmp_path / "outside.pdf"
    outside.write_bytes((FIXTURES_DIR / "price_hike.pdf").read_bytes())

    result = run_document(cfg, outside, stage="full")
    assert result.final_state == "QUARANTINED"
    assert result.reason_code == "PATH_OUTSIDE_INBOX"


def test_non_increasing_files_never_request_approval(tmp_path: Path):
    # Proves: Notices without price increase terminate in DONE without requesting approval.
    cfg, data_dir = _prepare_env(tmp_path)
    store = ApprovalStore(data_dir)
    sample = _copy_to_inbox(cfg, "no_change.pdf")

    result = run_document(cfg, sample, stage="full", store=store)
    assert result.final_state == "DONE"
    assert result.outcome == "NO_ACTION_NEEDED"
    assert len(store.list_all()) == 0


def test_browser_closed_on_keyboard_interrupt_during_wait(tmp_path: Path):
    # Proves: KeyboardInterrupt during approval wait loop propagates while guaranteeing browser cleanup.
    cfg, data_dir = _prepare_env(tmp_path)
    store = ApprovalStore(data_dir)
    browser = FakeBrowser()

    run_id = "run-kb-interrupt"
    sample = _copy_to_inbox(cfg, "price_hike.pdf")

    def _interrupt(seconds: float) -> None:
        raise KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        run_document(
            cfg,
            sample,
            run_id=run_id,
            stage="full",
            browser=browser,
            store=store,
            sleep_fn=_interrupt,
        )

    assert browser.closed is True
    # Record remains PENDING
    assert store.get(run_id).status == "PENDING"


def test_stage_analysis_and_prepare_traces_unchanged(tmp_path: Path):
    # Proves: Stage analysis (16 events) and stage prepare (20 events) traces remain unaffected in Phase 4.
    cfg, data_dir = _prepare_env(tmp_path)
    sample = _copy_to_inbox(cfg, "price_hike.pdf")

    # Stage analysis
    res_a = run_document(cfg, sample, stage="analysis")
    ev_a = read_trace(Path(res_a.trace_path))
    assert len(ev_a) == 16

    # Stage prepare
    browser_p = FakeBrowser()
    res_p = run_document(cfg, sample, stage="prepare", browser=browser_p)
    ev_p = read_trace(Path(res_p.trace_path))
    assert len(ev_p) == 20
