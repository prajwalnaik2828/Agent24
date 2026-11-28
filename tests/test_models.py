"""Tests for pydantic domain models, DocumentText container, and quarantine codes."""

import pytest
from pydantic import ValidationError

from agent.errors import QUARANTINE_CODES, Quarantine
from agent.models import (
    BillRecord,
    CatalogPlan,
    Comparison,
    DocumentText,
    ExtractedRenewal,
    Proposal,
    RunResult,
    ValidatedRenewal,
)


def test_ten_quarantine_codes_in_order():
    # Proves: QUARANTINE_CODES contains exactly the 10 specified error codes in order.
    expected = (
        "UNSUPPORTED_FILE_TYPE",
        "FILE_TYPE_MISMATCH",
        "FILE_TOO_LARGE",
        "EMPTY_DOCUMENT",
        "PATH_OUTSIDE_INBOX",
        "SUSPECTED_INJECTION",
        "PAYEE_MISMATCH",
        "MISSING_FIELDS",
        "INVALID_FIELDS",
        "PRICE_MISMATCH",
    )
    assert QUARANTINE_CODES == expected


def test_quarantine_exception_code_validation_and_str():
    # Proves: Quarantine exception rejects unknown codes and formats str as <CODE>: <message>.
    with pytest.raises(ValueError):
        Quarantine("UNKNOWN_CODE", "Some error")

    q = Quarantine("EMPTY_DOCUMENT", "File has no bytes")
    assert q.code == "EMPTY_DOCUMENT"
    assert q.message == "File has no bytes"
    assert str(q) == "EMPTY_DOCUMENT: File has no bytes"


def test_extracted_renewal_accepts_all_none():
    # Proves: ExtractedRenewal allows all fields to default to None.
    model = ExtractedRenewal()
    assert model.provider_name is None
    assert model.plan is None
    assert model.current_price is None


def test_extracted_renewal_forbids_extra_fields():
    # Proves: ExtractedRenewal rejects unexpected extra fields.
    with pytest.raises(ValidationError):
        ExtractedRenewal(extra_field="disallowed")


def test_extracted_renewal_rejects_numeric_values():
    # Proves: ExtractedRenewal rejects numbers where text is expected.
    with pytest.raises(ValidationError):
        ExtractedRenewal(current_price=49.99)


def test_document_text_repr_and_str_omits_raw_text():
    # Proves: DocumentText str and repr format matches specification and never contains raw text.
    secret_text = "Highly confidential notice text containing secret"
    sha = "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    doc = DocumentText(
        path="inbox/bill.txt",
        file_type="txt",
        text=secret_text,
        sha256=sha,
        length=len(secret_text),
    )
    expected_str = f"DocumentText(file_type=txt, length={len(secret_text)}, sha256=2cf24dba5fb0)"
    assert str(doc) == expected_str
    assert repr(doc) == expected_str
    assert secret_text not in str(doc)


def test_validated_renewal_is_frozen():
    # Proves: ValidatedRenewal is immutable once constructed.
    vr = ValidatedRenewal(
        provider_slug="brightwave",
        provider_name="Brightwave",
        plan="Fibre 100",
        currency="USD",
        current_price_cents=4999,
        new_price_cents=6499,
        period="monthly",
        renewal_date="2026-12-15",
        payee_name="Brightwave Ltd",
        payee_account="BW-1234",
        customer_account="ACCT-987",
    )
    with pytest.raises(ValidationError):
        vr.plan = "Fibre 200"


def test_comparison_model_is_frozen():
    # Proves: Comparison model is immutable once constructed.
    c = Comparison(
        current_price_cents=4999,
        new_price_cents=6499,
        difference_cents=1500,
        percent_change=30.01,
        is_increase=True,
    )
    with pytest.raises(ValidationError):
        c.difference_cents = 2000


def test_catalog_and_bill_record_frozen():
    # Proves: CatalogPlan and BillRecord models are frozen.
    plan = CatalogPlan(
        id="bw-100",
        provider="brightwave",
        name="Fibre 100",
        price_cents=6499,
        currency="USD",
        period="monthly",
        speed_mbps=100,
    )
    with pytest.raises(ValidationError):
        plan.name = "New Name"

    bill = BillRecord(
        id=1,
        provider="brightwave",
        plan="Fibre 100",
        price_cents=4999,
        currency="USD",
        period="monthly",
        billed_on="2026-01-01",
        payee_name="Brightwave Ltd",
        payee_account="BW-1234",
    )
    with pytest.raises(ValidationError):
        bill.price_cents = 5000


def test_proposal_and_run_result_models():
    # Proves: Proposal and RunResult instantiate with valid attributes.
    prop = Proposal(
        plan_id="bw-100-val",
        plan_name="Fibre 100 Value",
        price_cents=5299,
        period="monthly",
        saving_vs_new_cents=1200,
        summary="Saves USD 12.00",
    )
    assert prop.saving_vs_new_cents == 1200

    res = RunResult(
        run_id="run-123",
        final_state="PREPARE",
        outcome=None,
        reason_code=None,
        reason="ready for browser",
        proposal=prop,
        trace_path="traces/run-123.jsonl",
    )
    assert res.run_id == "run-123"
    assert res.proposal.plan_id == "bw-100-val"
