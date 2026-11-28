"""Tests for approval revocation semantics and policy G2 revocation checks."""

from __future__ import annotations

from pathlib import Path
import pytest

from agent.approvals import ApprovalStore
from agent.config import Config
from agent.context import RunContext
from agent.errors import ApprovalError
from agent.human_approval import decide
from agent.policy import check
from agent.trace import TraceWriter


def make_store_and_payload(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    store = ApprovalStore(data_dir)
    payload = {
        "run_id": "run-rev-01",
        "provider_slug": "brightwave",
        "plan_id": "bw-basic",
        "plan_name": "BrightWave Basic",
        "price_cents": 4900,
        "period": "monthly",
        "payee_name": "BrightWave Internet Inc",
        "payee_account": "BW-90123",
        "fields": {
            "plan_id": "bw-basic",
            "account_holder": "Sam Rivera",
            "account_number": "ACC-101",
            "contact_email": "sam@example.com",
        },
        "portal_origin": "http://127.0.0.1:5055",
    }
    return store, data_dir, payload


def test_mark_revoked_from_pending(tmp_path: Path) -> None:
    # Proves: mark_revoked transitions PENDING request to REVOKED and returns True.
    store, _, payload = make_store_and_payload(tmp_path)
    store.create_request("run-rev-01", payload)

    assert store.mark_revoked("run-rev-01") is True
    rec = store.get("run-rev-01")
    assert rec is not None
    assert rec.status == "REVOKED"


def test_mark_revoked_from_approved(tmp_path: Path) -> None:
    # Proves: mark_revoked transitions APPROVED request to REVOKED and returns True.
    store, data_dir, payload = make_store_and_payload(tmp_path)
    store.create_request("run-rev-02", payload)
    decide(data_dir, "run-rev-02", "APPROVED")

    assert store.mark_revoked("run-rev-02") is True
    rec = store.get("run-rev-02")
    assert rec is not None
    assert rec.status == "REVOKED"


@pytest.mark.parametrize("terminal_status", ["DENIED", "CONSUMED", "EXPIRED", "REVOKED"])
def test_mark_revoked_from_terminal_states_fails(tmp_path: Path, terminal_status: str) -> None:
    # Proves: mark_revoked returns False and does not alter terminal status records.
    store, data_dir, payload = make_store_and_payload(tmp_path)
    run_id = f"run-term-{terminal_status}"
    payload["run_id"] = run_id
    store.create_request(run_id, payload)

    if terminal_status == "DENIED":
        decide(data_dir, run_id, "DENIED")
    elif terminal_status == "CONSUMED":
        decide(data_dir, run_id, "APPROVED")
        store.mark_consumed(run_id)
    elif terminal_status == "EXPIRED":
        # Simulate time expiry
        import sqlite3
        conn = sqlite3.connect(data_dir / "approvals.sqlite")
        conn.execute("UPDATE approvals SET expires_at = '2000-01-01T00:00:00Z' WHERE run_id = ?", (run_id,))
        conn.commit()
        conn.close()
        store.mark_expired(run_id)
    elif terminal_status == "REVOKED":
        store.mark_revoked(run_id)

    assert store.mark_revoked(run_id) is False
    rec = store.get(run_id)
    assert rec is not None
    assert rec.status == terminal_status


def test_human_decide_fails_on_revoked_request(tmp_path: Path) -> None:
    # Proves: human decide fails with exact message 'request is REVOKED, not pending' on revoked request.
    store, data_dir, payload = make_store_and_payload(tmp_path)
    store.create_request("run-rev-03", payload)
    store.mark_revoked("run-rev-03")

    with pytest.raises(ApprovalError, match="request is REVOKED, not pending"):
        decide(data_dir, "run-rev-03", "APPROVED")


def test_policy_denies_submit_on_revoked_approval(tmp_path: Path) -> None:
    # Proves: policy denies submit_switch with G2 'approval was revoked' when status is REVOKED.
    store, data_dir, payload = make_store_and_payload(tmp_path)
    payload["run_id"] = "run-rev-04"
    store.create_request("run-rev-04", payload)
    store.mark_revoked("run-rev-04")

    config = Config(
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
        control_dir=tmp_path / "control",
        data_dir=data_dir,
        browser_headless=True,
    )
    writer = TraceWriter(config.trace_dir, "run-rev-04", config.secret_values())
    ctx = RunContext(
        run_id="run-rev-04",
        config=config,
        trace=writer,
        state="SUBMIT",
        step=1,
    )
    decision = check("submit_switch", {"run_id": "run-rev-04", "payload": payload}, ctx)
    assert decision.allowed is False
    assert decision.rule == "G2"
    assert "revoked" in decision.reason


def test_mark_revoked_idempotence(tmp_path: Path) -> None:
    # Proves: calling mark_revoked twice returns True first time, then False.
    store, _, payload = make_store_and_payload(tmp_path)
    store.create_request("run-rev-idem", payload)
    assert store.mark_revoked("run-rev-idem") is True
    assert store.mark_revoked("run-rev-idem") is False


def test_mark_revoked_nonexistent_record(tmp_path: Path) -> None:
    # Proves: mark_revoked on nonexistent run_id returns False.
    store, _, _ = make_store_and_payload(tmp_path)
    assert store.mark_revoked("run-does-not-exist") is False
