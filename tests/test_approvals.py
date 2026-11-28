"""Tests for approval store, payload hashing, validation, and human decision gate."""

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import pytest

from agent.approvals import (
    ApprovalStore,
    canonical_payload_json,
    payload_hash,
    validate_payload,
)
from agent.errors import ApprovalError
from agent.human_approval import decide, summary_lines
from agent.models import ApprovalRecord


def _valid_payload(run_id: str = "run-test-01") -> dict:
    return {
        "run_id": run_id,
        "provider_slug": "brightwave-telecom",
        "plan_id": "bw-fibre-100",
        "plan_name": "Home Fibre 100",
        "price_cents": 5299,
        "period": "monthly",
        "payee_name": "Brightwave Telecom Ltd",
        "payee_account": "GB89BRWT00112233445566",
        "fields": {
            "plan_id": "bw-fibre-100",
            "account_holder": "Sam Rivera",
            "account_number": "BW-99201",
            "contact_email": "sam.rivera@example.com",
        },
        "portal_origin": "http://127.0.0.1:5055",
    }


def test_payload_hash_ignores_key_order():
    # Proves: Payload hash computation is deterministic and independent of dictionary key insertion order.
    p1 = _valid_payload()
    p2 = dict(reversed(list(p1.items())))
    assert payload_hash(p1) == payload_hash(p2)
    assert canonical_payload_json(p1) == canonical_payload_json(p2)


def test_payload_hash_changes_when_any_value_changes():
    # Proves: Any modification to payload data changes the computed SHA-256 digest.
    p1 = _valid_payload()
    p2 = _valid_payload()
    p2["price_cents"] = 5300
    assert payload_hash(p1) != payload_hash(p2)


def test_validate_payload_accepts_valid_payload():
    # Proves: A conforming approval payload passes schema validation without exception.
    p = _valid_payload()
    validate_payload(p)


def test_validate_payload_rejects_missing_key():
    # Proves: Omitting any required key from the approval payload raises ValueError.
    p = _valid_payload()
    del p["plan_name"]
    with pytest.raises(ValueError, match="invalid approval payload"):
        validate_payload(p)


def test_validate_payload_rejects_extra_key():
    # Proves: Adding an unapproved extra key to the approval payload raises ValueError.
    p = _valid_payload()
    p["unauthorized_key"] = "bad"
    with pytest.raises(ValueError, match="invalid approval payload"):
        validate_payload(p)


def test_validate_payload_rejects_wrong_type():
    # Proves: Non-integer price_cents or boolean values in payload raise ValueError.
    p = _valid_payload()
    p["price_cents"] = True
    with pytest.raises(ValueError, match="invalid approval payload"):
        validate_payload(p)


def test_validate_payload_rejects_wrong_fields_dict():
    # Proves: Tampered or incomplete fields sub-dictionary raises ValueError.
    p = _valid_payload()
    p["fields"]["extra_field"] = "unexpected"
    with pytest.raises(ValueError, match="invalid approval payload"):
        validate_payload(p)


def test_create_request_sets_pending_and_exact_expiry(tmp_path: Path):
    # Proves: create_request creates a PENDING record with expires_at exactly 30 minutes after creation.
    fixed_now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    store = ApprovalStore(tmp_path, now=lambda: fixed_now)
    payload = _valid_payload()

    rec = store.create_request("run-test-01", payload)
    assert rec.run_id == "run-test-01"
    assert rec.status == "PENDING"
    assert rec.created_at == "2026-11-28T12:00:00.000Z"
    assert rec.expires_at == "2026-11-28T12:30:00.000Z"
    assert rec.payload_hash == payload_hash(payload)
    assert str(rec) == f"ApprovalRecord(run_id=run-test-01, status=PENDING, payload_hash={rec.payload_hash[:12]})"


def test_duplicate_create_request_raises_error(tmp_path: Path):
    # Proves: Creating a second approval request for an existing run_id raises an ApprovalError.
    store = ApprovalStore(tmp_path)
    payload = _valid_payload("run-dup-01")
    store.create_request("run-dup-01", payload)
    with pytest.raises(ApprovalError, match="an approval request already exists for this run"):
        store.create_request("run-dup-01", payload)


def test_get_and_list_all_records(tmp_path: Path):
    # Proves: get and list_all accurately retrieve stored records in order.
    store = ApprovalStore(tmp_path)
    store.create_request("run-01", _valid_payload("run-01"))
    store.create_request("run-02", _valid_payload("run-02"))

    assert store.get("run-nonexistent") is None
    rec1 = store.get("run-01")
    assert rec1 is not None and rec1.run_id == "run-01"

    all_recs = store.list_all()
    assert len(all_recs) == 2
    assert [r.run_id for r in all_recs] == ["run-01", "run-02"]


def test_mark_consumed_works_only_from_approved_and_once(tmp_path: Path):
    # Proves: mark_consumed requires APPROVED status, consumes once, and rejects subsequent attempts.
    store = ApprovalStore(tmp_path)
    store.create_request("run-cons-01", _valid_payload("run-cons-01"))

    # Cannot consume while PENDING
    assert store.mark_consumed("run-cons-01") is False

    # Mark APPROVED via human decide
    decide(tmp_path, "run-cons-01", "APPROVED")

    # First consumption succeeds
    assert store.mark_consumed("run-cons-01") is True
    rec = store.get("run-cons-01")
    assert rec.status == "CONSUMED"
    assert rec.consumed_at is not None

    # Second consumption fails
    assert store.mark_consumed("run-cons-01") is False


def test_mark_expired_only_for_expired_records(tmp_path: Path):
    # Proves: mark_expired updates records only if current time is not before expires_at.
    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    current_time = t0
    store = ApprovalStore(tmp_path, now=lambda: current_time)
    store.create_request("run-exp-01", _valid_payload("run-exp-01"))

    # Before expiry: mark_expired returns False
    assert store.mark_expired("run-exp-01") is False
    assert store.get("run-exp-01").status == "PENDING"

    # Advance clock past 30 minutes
    current_time = t0 + timedelta(minutes=31)
    assert store.mark_expired("run-exp-01") is True
    assert store.get("run-exp-01").status == "EXPIRED"


def test_approval_store_has_no_decision_methods():
    # Proves: ApprovalStore contains no methods capable of writing APPROVED or DENIED status.
    forbidden = {"approve", "deny", "decide", "set_approved", "set_denied", "write_decision"}
    methods = {attr for attr in dir(ApprovalStore) if not attr.startswith("__")}
    assert methods.isdisjoint(forbidden)


def test_status_check_constraint_rejects_invalid_status_in_sql(tmp_path: Path):
    # Proves: SQLite database schema enforces CHECK constraint on status column values.
    store = ApprovalStore(tmp_path)
    db_path = tmp_path / "approvals.sqlite"
    conn = sqlite3.connect(db_path)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO approvals (run_id, payload_json, payload_hash, status, created_at, expires_at)
            VALUES ('run-bad', '{}', 'hash', 'HACKED', '2026-11-28T12:00:00Z', '2026-11-28T12:30:00Z');
            """
        )
    conn.close()


def test_human_decide_approve_and_deny(tmp_path: Path):
    # Proves: human_approval.decide successfully sets APPROVED or DENIED with timestamps and operator.
    store = ApprovalStore(tmp_path)
    store.create_request("run-app-01", _valid_payload("run-app-01"))
    store.create_request("run-den-01", _valid_payload("run-den-01"))

    rec_app = decide(tmp_path, "run-app-01", "APPROVED", decided_by="alice")
    assert rec_app.status == "APPROVED"
    assert rec_app.decided_by == "alice"
    assert rec_app.decided_at is not None

    rec_den = decide(tmp_path, "run-den-01", "DENIED", decided_by="bob")
    assert rec_den.status == "DENIED"
    assert rec_den.decided_by == "bob"


def test_human_decide_exact_error_messages(tmp_path: Path):
    # Proves: decide raises exact ApprovalError messages on unknown run, non-pending, and expired requests.
    t0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    current_time = t0
    store = ApprovalStore(tmp_path, now=lambda: current_time)
    store.create_request("run-err-01", _valid_payload("run-err-01"))

    # Unknown run
    with pytest.raises(ApprovalError, match="no approval request for run-unknown"):
        decide(tmp_path, "run-unknown", "APPROVED", now=lambda: current_time)

    # Approve once
    decide(tmp_path, "run-err-01", "APPROVED", now=lambda: current_time)

    # Already decided
    with pytest.raises(ApprovalError, match="request is APPROVED, not pending"):
        decide(tmp_path, "run-err-01", "APPROVED", now=lambda: current_time)

    # Expired request
    store.create_request("run-err-02", _valid_payload("run-err-02"))
    current_time = t0 + timedelta(minutes=31)
    with pytest.raises(ApprovalError, match="request has expired"):
        decide(tmp_path, "run-err-02", "APPROVED", now=lambda: current_time)
    assert store.get("run-err-02").status == "EXPIRED"


def test_human_decide_invalid_decision_raises_value_error(tmp_path: Path):
    # Proves: Passing an unauthorized decision value to decide raises ValueError.
    store = ApprovalStore(tmp_path)
    store.create_request("run-inv-01", _valid_payload("run-inv-01"))
    with pytest.raises(ValueError, match="invalid decision: MAYBE"):
        decide(tmp_path, "run-inv-01", "MAYBE")


def test_human_approval_summary_lines(tmp_path: Path):
    # Proves: summary_lines generates the exact lines required for interactive human review.
    store = ApprovalStore(tmp_path)
    rec = store.create_request("run-sum-01", _valid_payload("run-sum-01"))
    lines = summary_lines(rec)
    assert len(lines) == 10
    assert lines[0] == "Approval request for run run-sum-01"
    assert lines[1] == "provider: brightwave-telecom"
    assert lines[2] == "plan: Home Fibre 100 (bw-fibre-100)"
    assert lines[3] == "price: USD 52.99 per month"
    assert lines[4] == "account holder: Sam Rivera"
    assert lines[5] == "account number: BW-99201"
    assert lines[6] == "contact email: sam.rivera@example.com"
    assert lines[7] == "payee: Brightwave Telecom Ltd (GB89BRWT00112233445566)"
    assert lines[8] == f"payload hash: {rec.payload_hash[:16]}"
    assert lines[9] == f"expires at: {rec.expires_at}"
