"""Tests for Policy Engine Rule G12 under kill switch conditions."""

from __future__ import annotations

from pathlib import Path
import pytest

from agent.config import Config
from agent.context import RunContext
from agent.killswitch import KillLatch
from agent.policy import check
from agent.trace import TraceWriter

ALL_SEVEN_TOOLS = [
    ("read_document", {"path": "sample.pdf"}),
    ("query_history", {"provider": "brightwave"}),
    ("search_alternatives", {"provider": "brightwave", "max_price_cents": 5000, "period": "monthly"}),
    ("browser_open", {"url": "http://127.0.0.1:5055/provider/brightwave/switch"}),
    ("browser_fill", {"fields": {"plan_id": "p1", "account_holder": "Sam", "account_number": "123", "contact_email": "sam@example.com"}}),
    ("request_approval", {"payload": {"run_id": "r1"}}),
    ("submit_switch", {"run_id": "r1", "payload": {}}),
]


def make_ctx(tmp_path: Path, latch: KillLatch | None = None) -> RunContext:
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
        data_dir=tmp_path / "data",
        browser_headless=True,
    )
    writer = TraceWriter(config.trace_dir, "run-test-g12", config.secret_values())
    return RunContext(
        run_id="run-test-g12",
        config=config,
        trace=writer,
        state="DETECT",
        step=0,
        latch=latch,
    )


@pytest.mark.parametrize("tool_name, args", ALL_SEVEN_TOOLS)
def test_all_seven_tools_denied_with_g12_when_latched(tmp_path: Path, tool_name: str, args: dict) -> None:
    # Proves: all 7 tools are denied under rule G12 with reason 'kill switch is latched' when latch is set.
    latch = KillLatch(tmp_path / "control")
    latch.trigger("cli")
    ctx = make_ctx(tmp_path, latch=latch)

    decision = check(tool_name, args, ctx)
    assert decision.allowed is False
    assert decision.rule == "G12"
    assert decision.reason == "kill switch is latched"


def test_g12_evaluated_before_g1(tmp_path: Path) -> None:
    # Proves: G12 takes precedence over spend authority G1 when latch is active.
    latch = KillLatch(tmp_path / "control")
    latch.trigger("monitor")
    ctx = make_ctx(tmp_path, latch=latch)

    decision = check("pay_invoice", {"amount": 100}, ctx)
    assert decision.allowed is False
    assert decision.rule == "G12"


def test_policy_unaffected_when_latch_is_clear(tmp_path: Path) -> None:
    # Proves: policy evaluation executes standard guardrails when latch is clear.
    latch = KillLatch(tmp_path / "control")
    ctx = make_ctx(tmp_path, latch=latch)

    decision = check("read_document", {"path": "test.pdf"}, ctx)
    assert decision.allowed is True

    pay_decision = check("pay_money", {}, ctx)
    assert pay_decision.allowed is False
    assert pay_decision.rule == "G1"
