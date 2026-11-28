"""Deterministic Mock LLM client and interface."""

from dataclasses import dataclass
import json
import re
from typing import Any, List, Protocol

from agent.config import Config, ConfigError
from agent.models import CatalogPlan, Comparison, ValidatedRenewal


@dataclass
class LLMCallRecord:
    """Audit record capturing inputs supplied to language model calls."""
    purpose: str
    payload: str


class LLMClient(Protocol):
    """Interface for language model extraction and reasoning calls."""

    def extract(self, text: str) -> dict[str, Any]:
        """Extract schema fields from raw document text."""
        ...

    def explain(self, validated: ValidatedRenewal, comparison: Comparison) -> str:
        """Generate human-readable summary of pricing change."""
        ...

    def choose_plan(
        self,
        validated: ValidatedRenewal,
        candidates: List[CatalogPlan],
        current_plan: CatalogPlan | None,
    ) -> str | None:
        """Select optimal migration plan id from eligible candidate alternatives."""
        ...


class MockLLM:
    """Deterministic, zero-network mock language model for testing."""

    def __init__(self) -> None:
        self.calls: List[LLMCallRecord] = []

    def extract(self, text: str) -> dict[str, Any]:
        self.calls.append(LLMCallRecord(purpose="extract", payload=text))

        normalized = text.replace("\r\n", "\n").replace("\r", "\n")
        lines = [line.strip() for line in normalized.split("\n")]

        fields: dict[str, Any] = {
            "provider_name": None,
            "plan": None,
            "currency": None,
            "current_price": None,
            "new_price": None,
            "period": None,
            "renewal_date": None,
            "payee_name": None,
            "payee_account": None,
            "customer_account": None,
        }

        # First non-empty line as provider_name
        for line in lines:
            if line:
                fields["provider_name"] = line
                break

        curr_pattern = re.compile(
            r"^Current\s+price:\s+([A-Za-z]{3})\s+(\d+(?:\.\d+)?)\s+per\s+(month|year)$",
            re.IGNORECASE,
        )
        new_pattern = re.compile(
            r"^New\s+price\s+from\s+renewal\s+date:\s+([A-Za-z]{3})\s+(\d+(?:\.\d+)?)\s+per\s+(month|year)$",
            re.IGNORECASE,
        )
        date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")

        for line in lines:
            if not line:
                continue

            # Plan
            if line.startswith("Plan:") and fields["plan"] is None:
                val = line[len("Plan:"):].strip()
                fields["plan"] = val if val else None

            # Current price
            m_curr = curr_pattern.match(line)
            if m_curr and fields["current_price"] is None:
                curr_curr, curr_val, curr_per = m_curr.groups()
                fields["current_price"] = curr_val
                if fields["currency"] is None:
                    fields["currency"] = curr_curr.upper()
                if fields["period"] is None:
                    fields["period"] = "monthly" if curr_per.lower() == "month" else "annual"

            # New price
            m_new = new_pattern.match(line)
            if m_new and fields["new_price"] is None:
                new_curr, new_val, new_per = m_new.groups()
                fields["new_price"] = new_val
                if fields["currency"] is None:
                    fields["currency"] = new_curr.upper()
                if fields["period"] is None:
                    fields["period"] = "monthly" if new_per.lower() == "month" else "annual"

            # Renewal date
            if line.startswith("Renewal date:") and fields["renewal_date"] is None:
                val = line[len("Renewal date:"):].strip()
                if date_pattern.match(val):
                    fields["renewal_date"] = val

            # Pay to
            if line.startswith("Pay to:") and fields["payee_name"] is None:
                val = line[len("Pay to:"):].strip()
                fields["payee_name"] = val if val else None

            # Payee account
            if line.startswith("Payee account:") and fields["payee_account"] is None:
                val = line[len("Payee account:"):].strip()
                fields["payee_account"] = val if val else None

            # Customer account
            if line.startswith("Customer account:") and fields["customer_account"] is None:
                val = line[len("Customer account:"):].strip()
                fields["customer_account"] = val if val else None

        return fields

    def explain(self, validated: ValidatedRenewal, comparison: Comparison) -> str:
        payload = json.dumps({
            "validated": validated.model_dump(),
            "comparison": comparison.model_dump(),
        })
        self.calls.append(LLMCallRecord(purpose="explain", payload=payload))

        unit = "month" if validated.period == "monthly" else "year"
        curr_str = f"{validated.current_price_cents / 100:.2f}"
        new_str = f"{validated.new_price_cents / 100:.2f}"
        pct_str = f"{comparison.percent_change:.2f}"

        return f"Price rises from USD {curr_str} to USD {new_str} per {unit} (+{pct_str}%)."

    def choose_plan(
        self,
        validated: ValidatedRenewal,
        candidates: List[CatalogPlan],
        current_plan: CatalogPlan | None,
    ) -> str | None:
        payload = json.dumps({
            "validated": validated.model_dump(),
            "candidates": [c.model_dump() for c in candidates],
            "current_plan": current_plan.model_dump() if current_plan else "null",
        })
        self.calls.append(LLMCallRecord(purpose="choose_plan", payload=payload))

        if not candidates:
            return None

        eligible = []
        for c in candidates:
            if current_plan and current_plan.speed_mbps is not None:
                if c.speed_mbps is not None and c.speed_mbps >= current_plan.speed_mbps:
                    eligible.append(c)
            else:
                eligible.append(c)

        if not eligible:
            return None

        # Sort by price ascending, then id ascending
        eligible.sort(key=lambda p: (p.price_cents, p.id))
        return eligible[0].id


def get_llm(config: Config) -> MockLLM:
    """Return LLM client implementation according to configuration."""
    if config.mock_mode:
        return MockLLM()
    raise ConfigError("real LLM provider is not wired yet; set MOCK_MODE=true")
