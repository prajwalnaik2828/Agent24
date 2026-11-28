"""Tests for policy engine stub."""

from pathlib import Path

from agent.config import load_config
from agent.context import RunContext
from agent.policy import PolicyDecision, check
from agent.trace import TraceWriter


def test_policy_stub_allows_all(tmp_path: Path):
    # Proves: The Phase 0 policy stub allows all actions with STUB rule and phase0-stub reason.
    cfg = load_config(env_file=None, environ={})
    writer = TraceWriter(tmp_path, "run-policy-test")
    ctx = RunContext(run_id="run-policy-test", config=cfg, trace=writer)

    decision = check("any_tool", {"param": 123}, ctx)
    assert isinstance(decision, PolicyDecision)
    assert decision.allowed is True
    assert decision.rule == "STUB"
    assert decision.reason.startswith("phase0-stub")
