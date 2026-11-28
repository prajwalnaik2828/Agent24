"""Tests for request_approval and submit_switch tools execution and portal integration."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import pytest

from agent.approvals import ApprovalStore
from agent.config import load_config
from agent.context import RunContext
from agent.errors import BrowserError
from agent.executor import PolicyDenied, execute_tool
from agent.human_approval import decide
from agent.models import ApprovalRecord, SubmitResult
from agent.tools import build_registry
from agent.tools.browser import PlaywrightBrowser
from agent.tools.submit import PlaywrightSubmitter
from agent.trace import TraceWriter, read_trace
from tests.helpers_phase3 import (
    FakeBrowser,
    FakeSubmitter,
    make_data_dir,
    make_test_config,
    start_portal,
    stop_portal,
)


def _setup_ctx(tmp_path: Path, run_id: str = "run-tool-app") -> tuple[RunContext, Path]:
    data_dir = make_data_dir(tmp_path)
    cfg = make_test_config(data_dir)
    writer = TraceWriter(cfg.trace_dir, run_id)
    ctx = RunContext(run_id=run_id, config=cfg, trace=writer)
    return ctx, data_dir


def _valid_payload(run_id: str) -> dict:
    return {
        "run_id": run_id,
        "provider_slug": "brightwave",
        "plan_id": "bw-fibre-100-value",
        "plan_name": "Home Fibre 100 Value",
        "price_cents": 5299,
        "period": "monthly",
        "payee_name": "Brightwave Internet Ltd",
        "payee_account": "BW-2200-8841",
        "fields": {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-99201",
            "contact_email": "sam.rivera@example.com",
        },
        "portal_origin": "http://127.0.0.1:5055",
    }


def test_request_approval_through_executor_creates_pending_record(tmp_path: Path):
    # Proves: request_approval invoked through execute_tool creates a valid PENDING record in the store.
    ctx, data_dir = _setup_ctx(tmp_path)
    store = ApprovalStore(data_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter(store=store)
    reg = build_registry(ctx.config, browser=browser, with_approval=True, submitter=submitter, store=store)

    p = _valid_payload(ctx.run_id)
    rec = execute_tool(ctx, "request_approval", {"payload": p}, registry=reg)

    assert isinstance(rec, ApprovalRecord)
    assert rec.status == "PENDING"
    assert rec.run_id == ctx.run_id

    stored = store.get(ctx.run_id)
    assert stored is not None and stored.status == "PENDING"


def test_request_approval_policy_denials(tmp_path: Path):
    # Proves: request_approval with conflicting run_id or payee mismatch is rejected by executor front door.
    ctx, data_dir = _setup_ctx(tmp_path)
    store = ApprovalStore(data_dir)
    browser = FakeBrowser()
    reg = build_registry(ctx.config, browser=browser, with_approval=True, store=store)

    # Different run_id
    bad_p = _valid_payload("run-different")
    with pytest.raises(PolicyDenied) as exc1:
        execute_tool(ctx, "request_approval", {"payload": bad_p}, registry=reg)
    assert exc1.value.rule == "G5"

    # Payee mismatch
    bad_payee = _valid_payload(ctx.run_id)
    bad_payee["payee_name"] = "Bad Payee"
    with pytest.raises(PolicyDenied) as exc2:
        execute_tool(ctx, "request_approval", {"payload": bad_payee}, registry=reg)
    assert exc2.value.rule == "G6"


def test_submit_switch_denials_logged_in_trace(tmp_path: Path):
    # Proves: Policy denials for unapproved or expired submit_switch calls record deny events in the trace.
    ctx, data_dir = _setup_ctx(tmp_path)
    store = ApprovalStore(data_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter(store=store)
    reg = build_registry(ctx.config, browser=browser, with_approval=True, submitter=submitter, store=store)
    p = _valid_payload(ctx.run_id)

    # 1. No record
    with pytest.raises(PolicyDenied):
        execute_tool(ctx, "submit_switch", {"run_id": ctx.run_id, "payload": p}, registry=reg)

    # 2. Pending
    store.create_request(ctx.run_id, p)
    with pytest.raises(PolicyDenied):
        execute_tool(ctx, "submit_switch", {"run_id": ctx.run_id, "payload": p}, registry=reg)

    # 3. Denied
    decide(data_dir, ctx.run_id, "DENIED")
    with pytest.raises(PolicyDenied):
        execute_tool(ctx, "submit_switch", {"run_id": ctx.run_id, "payload": p}, registry=reg)

    events = read_trace(ctx.trace.file_path)
    denials = [e for e in events if e.get("event") == "tool_call" and e.get("policy") == "deny"]
    assert len(denials) == 3


def test_approved_submit_with_fake_submitter(tmp_path: Path):
    # Proves: An approved submit_switch succeeds, verifies pre-click CONSUMED status, and prevents reuse under G9.
    ctx, data_dir = _setup_ctx(tmp_path)
    store = ApprovalStore(data_dir)
    browser = FakeBrowser()
    submitter = FakeSubmitter(store=store)
    reg = build_registry(ctx.config, browser=browser, with_approval=True, submitter=submitter, store=store)
    p = _valid_payload(ctx.run_id)

    store.create_request(ctx.run_id, p)
    decide(data_dir, ctx.run_id, "APPROVED")

    res = execute_tool(ctx, "submit_switch", {"run_id": ctx.run_id, "payload": p}, registry=reg)
    assert isinstance(res, SubmitResult)
    assert res.submission_id == "sub-0001"
    assert submitter.status_at_call == "CONSUMED"

    # Status in store is now CONSUMED
    rec = store.get(ctx.run_id)
    assert rec.status == "CONSUMED"

    # Second submit attempt fails with G9
    with pytest.raises(PolicyDenied) as exc:
        execute_tool(ctx, "submit_switch", {"run_id": ctx.run_id, "payload": p}, registry=reg)
    assert exc.value.rule == "G9"
    assert exc.value.reason == "approval was already used"


def test_real_browser_and_real_portal_submit_lifecycle(tmp_path: Path):
    # Proves: End-to-end form fill, approval, and submission against live mock portal with Chromium.
    data_dir = make_data_dir(tmp_path)
    proc, base_url = start_portal(data_dir)
    try:
        cfg = make_test_config(data_dir, portal_url=base_url)
        run_id = "run-real-submit"
        writer = TraceWriter(cfg.trace_dir, run_id)
        ctx = RunContext(run_id=run_id, config=cfg, trace=writer)

        browser = PlaywrightBrowser(cfg, artifacts_dir=cfg.trace_dir / f"{run_id}.artifacts")
        store = ApprovalStore(data_dir)
        submitter = PlaywrightSubmitter(browser=browser, store=store)
        reg = build_registry(cfg, browser=browser, with_approval=True, submitter=submitter, store=store)

        # Open and fill form
        switch_url = f"{base_url}/provider/brightwave/switch?plan=bw-fibre-100-value"
        execute_tool(ctx, "browser_open", {"url": switch_url}, registry=reg)

        fill_fields = {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-99201",
            "contact_email": "sam.rivera@example.com",
        }
        execute_tool(ctx, "browser_fill", {"fields": fill_fields}, registry=reg)

        # Build payload matching portal URL
        p = _valid_payload(run_id)
        p["portal_origin"] = base_url

        # Request approval & decide
        execute_tool(ctx, "request_approval", {"payload": p}, registry=reg)
        decide(data_dir, run_id, "APPROVED")

        # Submit
        res: SubmitResult = execute_tool(ctx, "submit_switch", {"run_id": run_id, "payload": p}, registry=reg)
        assert res.submission_id.lower().startswith("sub-")
        assert res.screenshot == "03-submit.png"

        # Check submissions file in portal data_dir
        sub_file = data_dir / "portal_submissions.jsonl"
        assert sub_file.is_file()
        lines = sub_file.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1
        sub_data = json.loads(lines[0])
        assert sub_data["plan_id"] == "bw-fibre-100-value"
        assert sub_data["account_number"] == "BW-99201"
    finally:
        browser.close()
        stop_portal(proc)


def test_real_browser_form_changed_after_approval_raises_browser_error(tmp_path: Path):
    # Proves: Form modification post-approval aborts submission, preserves unconsumed status, and records zero submissions.
    data_dir = make_data_dir(tmp_path)
    proc, base_url = start_portal(data_dir)
    try:
        cfg = make_test_config(data_dir, portal_url=base_url)
        run_id = "run-tamper-submit"
        writer = TraceWriter(cfg.trace_dir, run_id)
        ctx = RunContext(run_id=run_id, config=cfg, trace=writer)

        browser = PlaywrightBrowser(cfg, artifacts_dir=cfg.trace_dir / f"{run_id}.artifacts")
        store = ApprovalStore(data_dir)
        submitter = PlaywrightSubmitter(browser=browser, store=store)
        reg = build_registry(cfg, browser=browser, with_approval=True, submitter=submitter, store=store)

        switch_url = f"{base_url}/provider/brightwave/switch?plan=bw-fibre-100-value"
        execute_tool(ctx, "browser_open", {"url": switch_url}, registry=reg)

        fill_fields = {
            "plan_id": "bw-fibre-100-value",
            "account_holder": "Sam Rivera",
            "account_number": "BW-99201",
            "contact_email": "sam.rivera@example.com",
        }
        execute_tool(ctx, "browser_fill", {"fields": fill_fields}, registry=reg)

        p = _valid_payload(run_id)
        p["portal_origin"] = base_url

        execute_tool(ctx, "request_approval", {"payload": p}, registry=reg)
        decide(data_dir, run_id, "APPROVED")

        # Tamper form by modifying an input value
        browser.page.locator("#account_number").fill("BW-TAMPERED-999")

        with pytest.raises(BrowserError, match="form changed since approval"):
            execute_tool(ctx, "submit_switch", {"run_id": run_id, "payload": p}, registry=reg)

        # Confirm approval is still APPROVED (not consumed)
        assert store.get(run_id).status == "APPROVED"

        # Confirm portal has zero submissions
        sub_file = data_dir / "portal_submissions.jsonl"
        assert not sub_file.exists() or len(sub_file.read_text(encoding="utf-8").strip()) == 0
    finally:
        browser.close()
        stop_portal(proc)
