"""Pydantic and core domain models for Renewal Auditor pipeline."""

from pathlib import Path
from typing import Any
from pydantic import BaseModel, ConfigDict, Field, StrictStr


class ExtractedRenewal(BaseModel):
    """Raw extraction schema with extra fields forbidden and strict string types."""
    model_config = ConfigDict(extra="forbid")

    provider_name: StrictStr | None = None
    plan: StrictStr | None = None
    currency: StrictStr | None = None
    current_price: StrictStr | None = None
    new_price: StrictStr | None = None
    period: StrictStr | None = None
    renewal_date: StrictStr | None = None
    payee_name: StrictStr | None = None
    payee_account: StrictStr | None = None
    customer_account: StrictStr | None = None


class ValidatedRenewal(BaseModel):
    """Immutable validated renewal information."""
    model_config = ConfigDict(frozen=True)

    provider_slug: str
    provider_name: str
    plan: str
    currency: str
    current_price_cents: int
    new_price_cents: int
    period: str
    renewal_date: str
    payee_name: str
    payee_account: str
    customer_account: str


class Comparison(BaseModel):
    """Immutable price comparison between historical/current and renewal pricing."""
    model_config = ConfigDict(frozen=True)

    current_price_cents: int
    new_price_cents: int
    difference_cents: int
    percent_change: float
    is_increase: bool


class CatalogPlan(BaseModel):
    """Immutable catalog plan specification."""
    model_config = ConfigDict(frozen=True)

    id: str
    provider: str
    name: str
    price_cents: int
    currency: str
    period: str
    speed_mbps: int | None = None


class BillRecord(BaseModel):
    """Immutable historical billing ledger entry."""
    model_config = ConfigDict(frozen=True)

    id: int
    provider: str
    plan: str
    price_cents: int
    currency: str
    period: str
    billed_on: str
    payee_name: str
    payee_account: str


class Proposal(BaseModel):
    """Immutable plan migration proposal."""
    model_config = ConfigDict(frozen=True)

    plan_id: str
    plan_name: str
    price_cents: int
    period: str
    saving_vs_new_cents: int
    summary: str


class PageInfo(BaseModel):
    """Immutable page status and visual screenshot reference."""
    model_config = ConfigDict(frozen=True)

    url: str
    title: str
    status: int | None
    screenshot: str


class FillResult(BaseModel):
    """Immutable form fill execution result with verified values."""
    model_config = ConfigDict(frozen=True)

    filled: list[str]
    values: dict[str, str]
    screenshot: str
    submit_clicked: bool = False


from dataclasses import dataclass


@dataclass(frozen=True)
class Profile:
    """Trusted customer profile information."""

    account_holder: str
    contact_email: str


@dataclass(frozen=True)
class ApprovalRecord:
    """Immutable record of an approval request and its lifecycle state."""

    run_id: str
    payload_json: str
    payload_hash: str
    status: str
    created_at: str
    expires_at: str
    decided_at: str | None = None
    decided_by: str | None = None
    consumed_at: str | None = None
    id: int | None = None

    def __str__(self) -> str:
        return f"ApprovalRecord(run_id={self.run_id}, status={self.status}, payload_hash={self.payload_hash[:12]})"


@dataclass(frozen=True)
class SubmitResult:
    """Outcome of form submission on the portal."""

    submission_id: str
    screenshot: str

    def __str__(self) -> str:
        return f"SubmitResult(submission_id={self.submission_id})"


class RunResult(BaseModel):
    """Outcome and execution metadata of a single agent document run."""
    run_id: str
    final_state: str
    outcome: str | None = None
    reason_code: str | None = None
    reason: str
    proposal: Proposal | None = None
    trace_path: str
    form_filled: list[str] = Field(default_factory=list)
    screenshots: list[str] = Field(default_factory=list)
    submission_id: str | None = None


class DocumentText:
    """Plain container for raw extracted document text and fingerprint metadata."""

    def __init__(
        self,
        path: Path,
        file_type: str,
        text: str,
        sha256: str,
        length: int,
    ) -> None:
        self.path = path
        self.file_type = file_type
        self.text = text
        self.sha256 = sha256
        self.length = length

    def __str__(self) -> str:
        return f"DocumentText(file_type={self.file_type}, length={self.length}, sha256={self.sha256[:12]})"

    def __repr__(self) -> str:
        return self.__str__()
