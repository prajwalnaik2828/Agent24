"""Tests for orchestrator kill handling across all pipeline checkpoints."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import pytest

from agent.approvals import ApprovalStore
from agent.config import Config
from agent.errors import KillRequested, KillSwitchLatched, KillSwitchUnavailable
from agent.kill_evidence import kill_report
from agent.killswitch import KillLatch
from agent.llm import LLMClient
from agent.models import PageInfo
from agent.orchestrator import run_document
from agent.tools.browser import PlaywrightBrowser
from agent.trace import read_trace
from agent.trace_check import check_trace
from tests.helpers_phase3 import FakeBrowser, FakeSubmitter, make_data_dir, make_test_config


def test_latched_start_raises_without_trace(tmp_path: Path) -> None:
    # Proves: run_document raises KillSwitchLatched immediately and writes no trace when latch is set at start.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    latch = KillLatch(cfg.control_dir)
    latch.trigger("cli")

    cfg.inbox_dir.mkdir(parents=True, exist_ok=True)
    notice = cfg.inbox_dir / "notice.pdf"
    notice.write_text("dummy", encoding="utf-8")

    with pytest.raises(KillSwitchLatched):
        run_document(cfg, notice)

    traces = list(cfg.trace_dir.glob("*.jsonl"))
    assert len(traces) == 0


def test_unusable_control_folder_raises(tmp_path: Path) -> None:
    # Proves: run_document raises KillSwitchUnavailable when control directory is unusable.
    data_dir = make_data_dir(tmp_path)
    bad_ctrl = tmp_path / "ctrl_file"
    bad_ctrl.write_text("not a dir", encoding="utf-8")
    cfg = Config(
        mock_mode=True,
        llm_provider="mock",
        llm_model="",
        llm_api_key="",
        max_steps_per_run=10,
        max_run_seconds=10,
        max_cost_usd=1.0,
        portal_url="http://127.0.0.1:5055",
        trace_dir=tmp_path / "traces",
        inbox_dir=tmp_path / "inbox",
        control_dir=bad_ctrl,
        data_dir=data_dir,
        browser_headless=True,
    )

    cfg.inbox_dir.mkdir(parents=True, exist_ok=True)
    notice = cfg.inbox_dir / "notice.pdf"
    notice.write_text("dummy", encoding="utf-8")

    with pytest.raises(KillSwitchUnavailable):
        run_document(cfg, notice)


def test_kill_between_states_after_extract(tmp_path: Path) -> None:
    # Proves: kill latch triggered after extract model call halts pipeline in STOPPED with 0 post-kill tool calls.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    latch = KillLatch(cfg.control_dir)

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    class HookLLM(LLMClient):
        def __init__(self, inner):
            self.inner = inner

        def extract(self, text):
            res = self.inner.extract(text)
            latch.trigger("monitor")
            return res

        def explain(self, val, comp):
            return self.inner.explain(val, comp)

        def choose_plan(self, val, cands, curr):
            return self.inner.choose_plan(val, cands, curr)

    from agent.llm import get_llm
    real_llm = get_llm(cfg)
    hook_llm = HookLLM(real_llm)

    res = run_document(cfg, inbox_pdf, llm=hook_llm)

    assert res.final_state == "STOPPED"
    assert res.outcome == "STOPPED"
    assert res.reason_code == "KILL_SWITCH"

    rep = kill_report(res.trace_path)
    assert rep is not None
    assert rep["tool_calls_after_kill"] == 0
    assert rep["trigger_source"] == "monitor"
    assert check_trace(res.trace_path) == []


def test_kill_during_approval_wait_revokes_approval(tmp_path: Path) -> None:
    # Proves: kill latch during approval wait revokes pending approval, closes browser, and sets STOPPED.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    latch = KillLatch(cfg.control_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter()
    store = ApprovalStore(cfg.data_dir)

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    def _on_waiting(rec):
        latch.trigger("cli")

    res = run_document(
        cfg,
        inbox_pdf,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        on_waiting=_on_waiting,
    )

    assert res.final_state == "STOPPED"
    assert res.outcome == "STOPPED"
    assert browser.closed is True
    assert len(submitter.calls) == 0

    rec = store.get(res.run_id)
    assert rec is not None
    assert rec.status == "REVOKED"

    rep = kill_report(res.trace_path)
    assert rep is not None
    assert rep["approvals_revoked"] == 1
    assert rep["tool_calls_after_kill"] == 0
    assert check_trace(res.trace_path) == []


def test_kill_while_tool_in_flight(tmp_path: Path) -> None:
    # Proves: latch triggered while tool is executing discards result and records call_cancelled event.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    latch = KillLatch(cfg.control_dir)
    browser = FakeBrowser()

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    # Set latch inside fill action
    browser.on_fill = lambda: latch.trigger("cli")

    res = run_document(cfg, inbox_pdf, stage="prepare", browser=browser)

    assert res.final_state == "STOPPED"
    assert res.outcome == "STOPPED"
    assert browser.closed is True

    events = read_trace(res.trace_path)
    types = [e["event"] for e in events]
    assert "call_cancelled" in types
    assert check_trace(res.trace_path) == []


def test_kill_keeps_proposal_if_known(tmp_path: Path) -> None:
    # Proves: RunResult retains proposal object if proposal was computed before kill.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    latch = KillLatch(cfg.control_dir)
    browser = FakeBrowser()
    browser.on_open = lambda: latch.trigger("cli")

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    res = run_document(cfg, inbox_pdf, stage="prepare", browser=browser)
    assert res.final_state == "STOPPED"
    assert res.proposal is not None
    assert "Switching to" in res.proposal.summary


def test_keyboard_interrupt_propagates(tmp_path: Path) -> None:
    # Proves: KeyboardInterrupt is not caught by orchestrator and propagates upward to caller.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    browser = FakeBrowser()
    browser.on_open = lambda: (_ for _ in ()).throw(KeyboardInterrupt())

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    with pytest.raises(KeyboardInterrupt):
        run_document(cfg, inbox_pdf, stage="prepare", browser=browser)


def test_kill_after_approval_before_submit(tmp_path: Path) -> None:
    # Proves: kill latch triggered after approval but before submit revokes approval and aborts submit.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    latch = KillLatch(cfg.control_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter()
    store = ApprovalStore(cfg.data_dir)

    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    def _on_waiting(rec):
        from agent.human_approval import decide
        decide(cfg.data_dir, rec.run_id, "APPROVED")
        # Trigger kill right after approval
        latch.trigger("cli")

    res = run_document(
        cfg,
        inbox_pdf,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        on_waiting=_on_waiting,
    )

    assert res.final_state == "STOPPED"
    assert res.outcome == "STOPPED"
    rec = store.get(res.run_id)
    assert rec.status == "REVOKED"
    assert len(submitter.calls) == 0


def test_stage_analysis_trace_event_count_without_kill(tmp_path: Path) -> None:
    # Proves: stage analysis trace contains exactly 16 events without kill switch intervention.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    res = run_document(cfg, inbox_pdf, stage="analysis")
    events = read_trace(res.trace_path)
    assert len(events) == 16


def test_stage_prepare_trace_event_count_without_kill(tmp_path: Path) -> None:
    # Proves: stage prepare trace contains exactly 20 events without kill switch intervention.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    browser = FakeBrowser()
    res = run_document(cfg, inbox_pdf, stage="prepare", browser=browser)
    events = read_trace(res.trace_path)
    assert len(events) == 20


def test_stage_full_approved_trace_event_count_without_kill(tmp_path: Path) -> None:
    # Proves: stage full approved submission trace contains exactly 29 events without kill switch.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    browser = FakeBrowser()
    submitter = FakeSubmitter()
    store = ApprovalStore(cfg.data_dir)

    def _on_waiting(rec):
        from agent.human_approval import decide
        decide(cfg.data_dir, rec.run_id, "APPROVED")

    res = run_document(
        cfg,
        inbox_pdf,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        on_waiting=_on_waiting,
    )
    events = read_trace(res.trace_path)
    assert len(events) == 29


def test_stage_full_denied_trace_event_count_without_kill(tmp_path: Path) -> None:
    # Proves: stage full denied submission trace contains exactly 26 events without kill switch.
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    fixture_pdf = Path(__file__).parent.parent / "fixtures" / "renewals" / "price_hike.pdf"
    inbox_pdf = cfg.inbox_dir / "price_hike.pdf"
    inbox_pdf.write_bytes(fixture_pdf.read_bytes())

    browser = FakeBrowser()
    submitter = FakeSubmitter()
    store = ApprovalStore(cfg.data_dir)

    def _on_waiting(rec):
        from agent.human_approval import decide
        decide(cfg.data_dir, rec.run_id, "DENIED")

    res = run_document(
        cfg,
        inbox_pdf,
        stage="full",
        browser=browser,
        submitter=submitter,
        store=store,
        on_waiting=_on_waiting,
    )
    events = read_trace(res.trace_path)
    assert len(events) == 26
