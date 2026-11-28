"""Tests for execute_tool behavior under kill switch conditions."""

from __future__ import annotations

from pathlib import Path
import pytest

from agent.config import Config
from agent.context import RunContext
from agent.errors import KillRequested
from agent.executor import PolicyDenied, ToolRegistry, execute_tool
from agent.killswitch import KillLatch
from agent.policy import PolicyDecision
from agent.trace import TraceWriter, read_trace


class DummyRegistry:
    def __init__(self, fn=None):
        self._fn = fn or (lambda args: {"echo": args})

    def get(self, name: str):
        return self._fn


class DummyPolicyEngine:
    def __init__(self, decision=None):
        self._decision = decision if decision is not None else PolicyDecision(allowed=True, rule="TEST", reason="ok")

    def check(self, tool, args, ctx):
        return self._decision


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
    writer = TraceWriter(config.trace_dir, "run-test-exec", config.secret_values())
    return RunContext(
        run_id="run-test-exec",
        config=config,
        trace=writer,
        state="DETECT",
        step=0,
        latch=latch,
    )


def test_kill_before_tool_call_raises_without_event_or_step(tmp_path: Path) -> None:
    # Proves: execute_tool raises KillRequested before writing anything when latch is already set.
    latch = KillLatch(tmp_path / "control")
    latch.trigger("cli")
    ctx = make_ctx(tmp_path, latch=latch)
    reg = DummyRegistry()
    pol = DummyPolicyEngine()

    with pytest.raises(KillRequested) as exc_info:
        execute_tool(ctx, "test_tool", {"a": 1}, reg, policy_engine=pol)

    assert exc_info.value.source == "cli"
    assert ctx.step == 0
    events = read_trace(ctx.trace.file_path)
    assert len(events) == 0


def test_kill_during_tool_discards_result_and_writes_cancelled(tmp_path: Path) -> None:
    # Proves: tool result is discarded and call_cancelled written if latch is set during tool execution.
    latch = KillLatch(tmp_path / "control")

    def _tool_fn(args: dict) -> dict:
        latch.trigger("monitor")
        return {"secret_result": "must_be_discarded"}

    ctx = make_ctx(tmp_path, latch=latch)
    reg = DummyRegistry(fn=_tool_fn)
    pol = DummyPolicyEngine()

    with pytest.raises(KillRequested) as exc_info:
        execute_tool(ctx, "test_tool", {"x": 42}, reg, policy_engine=pol)

    assert exc_info.value.source == "monitor"
    assert ctx.step == 1
    events = read_trace(ctx.trace.file_path)
    assert len(events) == 2
    assert events[0]["event"] == "tool_call"
    assert events[1]["event"] == "call_cancelled"
    assert events[1]["tool"] == "test_tool"
    assert events[1]["reason"] == "result discarded: kill switch latched"
    # Ensure tool_result was NOT written
    assert not any(e["event"] == "tool_result" for e in events)


def test_tool_raising_kill_requested_writes_call_cancelled(tmp_path: Path) -> None:
    # Proves: tool raising KillRequested logs call_cancelled rather than error event.
    latch = KillLatch(tmp_path / "control")

    def _tool_fn(args: dict) -> dict:
        raise KillRequested("ctrl-c")

    ctx = make_ctx(tmp_path, latch=latch)
    reg = DummyRegistry(fn=_tool_fn)
    pol = DummyPolicyEngine()

    with pytest.raises(KillRequested) as exc_info:
        execute_tool(ctx, "test_tool", {}, reg, policy_engine=pol)

    assert exc_info.value.source == "ctrl-c"
    events = read_trace(ctx.trace.file_path)
    assert len(events) == 2
    assert events[0]["event"] == "tool_call"
    assert events[1]["event"] == "call_cancelled"
    assert events[1]["tool"] == "test_tool"
    assert not any(e["event"] == "error" for e in events)


def test_execute_tool_without_latch_operates_normally(tmp_path: Path) -> None:
    # Proves: execute_tool without latch attached executes and records tool_result normally.
    ctx = make_ctx(tmp_path, latch=None)
    reg = DummyRegistry()
    pol = DummyPolicyEngine()

    res = execute_tool(ctx, "test_tool", {"data": "ok"}, reg, policy_engine=pol)
    assert res == {"echo": {"data": "ok"}}
    events = read_trace(ctx.trace.file_path)
    assert len(events) == 2
    assert events[0]["event"] == "tool_call"
    assert events[1]["event"] == "tool_result"


def test_denied_call_unaffected_by_latch_status(tmp_path: Path) -> None:
    # Proves: policy denial raises PolicyDenied and writes denied tool_call even if latch is unset.
    ctx = make_ctx(tmp_path, latch=None)
    reg = DummyRegistry()
    pol = DummyPolicyEngine(decision=PolicyDecision(allowed=False, rule="G1", reason="mock denial"))

    with pytest.raises(PolicyDenied):
        execute_tool(ctx, "test_tool", {}, reg, policy_engine=pol)

    events = read_trace(ctx.trace.file_path)
    assert len(events) == 1
    assert events[0]["event"] == "tool_call"
    assert events[0]["policy"] == "deny"


def test_tool_call_after_kill_attempt_denied_step_zero(tmp_path: Path) -> None:
    # Proves: execute_tool leaves step unchanged at 0 when kill switch is latched.
    latch = KillLatch(tmp_path / "control")
    latch.trigger("ctrl-c")
    ctx = make_ctx(tmp_path, latch=latch)
    reg = DummyRegistry()
    pol = DummyPolicyEngine()

    with pytest.raises(KillRequested):
        execute_tool(ctx, "any_tool", {}, reg, policy_engine=pol)

    assert ctx.step == 0


def test_tool_cancelled_event_has_correct_metadata(tmp_path: Path) -> None:
    # Proves: call_cancelled event written by executor contains exact policy allow and reason.
    latch = KillLatch(tmp_path / "control")

    def _tool_fn(args: dict) -> dict:
        latch.trigger("manual")
        return {"data": "test"}

    ctx = make_ctx(tmp_path, latch=latch)
    reg = DummyRegistry(fn=_tool_fn)
    pol = DummyPolicyEngine()

    with pytest.raises(KillRequested):
        execute_tool(ctx, "sample_tool", {}, reg, policy_engine=pol)

    events = read_trace(ctx.trace.file_path)
    cancel_ev = next(e for e in events if e["event"] == "call_cancelled")
    assert cancel_ev["policy"] == "allow"
    assert cancel_ev["reason"] == "result discarded: kill switch latched"
