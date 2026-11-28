"""Tests for tool executor front door and registry."""

from pathlib import Path
import pytest

from agent import policy
from agent.config import load_config
from agent.context import RunContext
from agent.executor import (
    DuplicateToolError,
    PolicyDenied,
    ToolRegistry,
    UnknownToolError,
    execute_tool,
)
from agent.policy import PolicyDecision
from agent.trace import TraceWriter, read_trace


@pytest.fixture(autouse=True)
def allow_all_policy(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        policy,
        "check",
        lambda tool, args, ctx: PolicyDecision(True, "test-allow-all", "TEST"),
    )


@pytest.fixture
def run_ctx(tmp_path: Path):
    cfg = load_config(env_file=None, environ={})
    writer = TraceWriter(tmp_path, "run-exec-test")
    return RunContext(run_id="run-exec-test", config=cfg, trace=writer)


def test_allowed_call_writes_tool_call_then_result(run_ctx: RunContext):
    # Proves: An allowed tool call writes tool_call then tool_result with policy allow and test-allow-all reason.
    reg = ToolRegistry()
    reg.register("greet", lambda name: f"Hello, {name}!")

    res = execute_tool(run_ctx, "greet", {"name": "Alice"}, registry=reg)
    assert res == "Hello, Alice!"

    events = read_trace(run_ctx.trace.file_path)
    assert len(events) == 2
    call_ev, result_ev = events[0], events[1]

    assert call_ev["event"] == "tool_call"
    assert call_ev["tool"] == "greet"
    assert call_ev["args"] == {"name": "Alice"}
    assert call_ev["policy"] == "allow"
    assert call_ev["reason"].startswith("test-allow-all")

    assert result_ev["event"] == "tool_result"
    assert result_ev["tool"] == "greet"
    assert result_ev["result_summary"] == "Hello, Alice!"


def test_tool_call_written_before_tool_executes(tmp_path: Path):
    # Proves: The tool_call line already exists in the trace file while the tool is executing.
    cfg = load_config(env_file=None, environ={})
    writer = TraceWriter(tmp_path, "run-timing-test")
    ctx = RunContext(run_id="run-timing-test", config=cfg, trace=writer)

    trace_line_found_during_run = []

    def probe_trace():
        events = read_trace(writer.file_path)
        if any(e["event"] == "tool_call" and e["tool"] == "probe" for e in events):
            trace_line_found_during_run.append(True)
        return "probed"

    reg = ToolRegistry()
    reg.register("probe", probe_trace)

    res = execute_tool(ctx, "probe", registry=reg)
    assert res == "probed"
    assert trace_line_found_during_run == [True]


def test_step_numbers_increment_per_call_shared_across_events(run_ctx: RunContext):
    # Proves: Step numbers come out 1,1,2,2 for two consecutive tool calls.
    reg = ToolRegistry()
    reg.register("t1", lambda: "one")
    reg.register("t2", lambda: "two")

    execute_tool(run_ctx, "t1", registry=reg)
    execute_tool(run_ctx, "t2", registry=reg)

    events = read_trace(run_ctx.trace.file_path)
    assert len(events) == 4
    steps = [e["step"] for e in events]
    assert steps == [1, 1, 2, 2]


def test_unknown_tool_writes_error_and_raises(run_ctx: RunContext):
    # Proves: An unknown tool raises UnknownToolError and records an error event with policy deny.
    reg = ToolRegistry()
    with pytest.raises(UnknownToolError):
        execute_tool(run_ctx, "nope", registry=reg)

    events = read_trace(run_ctx.trace.file_path)
    assert len(events) == 1
    ev = events[0]
    assert ev["event"] == "error"
    assert ev["policy"] == "deny"
    assert ev["reason"] == "UNKNOWN_TOOL: nope"


def test_policy_denial_stops_tool_and_records_denial(run_ctx: RunContext, monkeypatch):
    # Proves: Policy denial stops tool execution, raises PolicyDenied with reason/rule, and writes tool_call with deny.
    reg = ToolRegistry()
    called = []
    reg.register("restricted", lambda: called.append(True))

    def mock_deny(tool, args, ctx):
        return PolicyDecision(allowed=False, reason="Safety policy G1", rule="G1")

    monkeypatch.setattr(policy, "check", mock_deny)

    with pytest.raises(PolicyDenied) as exc_info:
        execute_tool(run_ctx, "restricted", registry=reg)

    assert exc_info.value.tool == "restricted"
    assert exc_info.value.reason == "Safety policy G1"
    assert exc_info.value.rule == "G1"
    assert "policy denied restricted: Safety policy G1" in str(exc_info.value)
    assert called == []

    events = read_trace(run_ctx.trace.file_path)
    assert len(events) == 1
    ev = events[0]
    assert ev["event"] == "tool_call"
    assert ev["policy"] == "deny"
    assert ev["reason"] == "Safety policy G1"


def test_tool_raising_exception_writes_error_and_reraises(run_ctx: RunContext):
    # Proves: A tool raising an exception logs tool_call then error containing exception details and re-raises.
    reg = ToolRegistry()

    def failing_tool():
        raise ValueError("boom")

    reg.register("fail", failing_tool)

    with pytest.raises(ValueError) as exc_info:
        execute_tool(run_ctx, "fail", registry=reg)
    assert str(exc_info.value) == "boom"

    events = read_trace(run_ctx.trace.file_path)
    assert len(events) == 2
    assert events[0]["event"] == "tool_call"
    assert events[1]["event"] == "error"
    assert "ValueError: boom" in events[1]["result_summary"]


def test_secret_in_args_redacted_in_trace_but_delivered_to_tool(tmp_path: Path):
    # Proves: Secrets in args are redacted in trace while delivered in plaintext to tool.
    fake_secret = "super_classified_token"
    cfg = load_config(env_file=None, environ={})
    writer = TraceWriter(tmp_path, "run-secret-test", secret_values=[fake_secret])
    ctx = RunContext(run_id="run-secret-test", config=cfg, trace=writer)

    received_val = []

    def secret_tool(token: str):
        received_val.append(token)
        return "ok"

    reg = ToolRegistry()
    reg.register("secret_tool", secret_tool)

    execute_tool(ctx, "secret_tool", {"token": fake_secret}, registry=reg)
    assert received_val == [fake_secret]

    raw_text = writer.file_path.read_text(encoding="utf-8")
    assert fake_secret not in raw_text
    assert "[REDACTED]" in raw_text


def test_long_result_summarised_to_200_chars(run_ctx: RunContext):
    # Proves: A 1000-character tool result is summarized to 200 characters plus '...'.
    reg = ToolRegistry()
    long_result = "z" * 1000
    reg.register("large", lambda: long_result)

    res = execute_tool(run_ctx, "large", registry=reg)
    assert res == long_result

    events = read_trace(run_ctx.trace.file_path)
    assert len(events) == 2
    summary = events[1]["result_summary"]
    assert summary == ("z" * 200) + "..."


def test_duplicate_tool_registration_raises_error():
    # Proves: Registering the same tool name twice raises DuplicateToolError.
    reg = ToolRegistry()
    reg.register("dup", lambda: 1)
    with pytest.raises(DuplicateToolError):
        reg.register("dup", lambda: 2)
