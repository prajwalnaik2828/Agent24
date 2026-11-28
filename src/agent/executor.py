"""Single execution front door for invoking tools safely with audit logging."""

import inspect
from typing import Any, Callable

from agent import policy
from agent.context import RunContext
from agent.errors import KillRequested


class UnknownToolError(Exception):
    """Raised when an unregistered tool is requested."""
    pass


class DuplicateToolError(Exception):
    """Raised when attempting to register a tool name that already exists."""
    pass


class PolicyDenied(Exception):
    """Raised when a policy rule denies execution of a tool."""

    def __init__(self, tool: str, reason: str, rule: str) -> None:
        self.tool = tool
        self.reason = reason
        self.rule = rule
        super().__init__(f"policy denied {tool}: {reason}")


class ToolRegistry:
    """Registry maintaining available tool implementations."""

    def __init__(self) -> None:
        self._tools: dict[str, Callable[..., Any]] = {}

    def register(self, name: str, fn: Callable[..., Any]) -> None:
        """Register a tool callable under the given name."""
        if name in self._tools:
            raise DuplicateToolError(f"Tool already registered: {name}")
        self._tools[name] = fn

    def get(self, name: str) -> Callable[..., Any] | None:
        """Retrieve tool callable by name."""
        return self._tools.get(name)


REGISTRY = ToolRegistry()


def _invoke_tool(fn: Callable[..., Any], args: Any) -> Any:
    """Invoke tool callable with provided arguments flexibly."""
    if args is None:
        try:
            sig = inspect.signature(fn)
            if len(sig.parameters) == 0:
                return fn()
        except (ValueError, TypeError):
            pass
        return fn()

    if isinstance(args, dict):
        try:
            sig = inspect.signature(fn)
            params = sig.parameters
            has_var_keyword = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
            param_names = set(params.keys())
            if has_var_keyword or (params and set(args.keys()).issubset(param_names)):
                return fn(**args)
            if len(params) == 1 and not has_var_keyword:
                return fn(args)
        except (ValueError, TypeError):
            pass

        try:
            return fn(**args)
        except TypeError:
            return fn(args)

    return fn(args)


def execute_tool(
    ctx: RunContext,
    name: str,
    args: dict[str, Any] | None = None,
    registry: ToolRegistry = REGISTRY,
    policy_engine: Any = None,
) -> Any:
    """Execute a registered tool through policy and audit gates in strict order."""
    # Step 0: Check kill switch before taking step or writing anything
    ctx.check_kill()

    # Step 1: take the next step number
    step = ctx.next_step()

    # Step 2: lookup tool; if not found, log error and raise UnknownToolError
    tool_fn = registry.get(name)
    if tool_fn is None:
        ctx.trace.write_event(
            step=step,
            state=ctx.state,
            event="error",
            tool=name,
            args=args,
            policy="deny",
            reason=f"UNKNOWN_TOOL: {name}",
        )
        raise UnknownToolError(f"Tool not found: {name}")

    # Step 3: ask policy.check
    if policy_engine is not None:
        decision = policy_engine.check(name, args, ctx)
    else:
        decision = policy.check(name, args, ctx)

    # Step 4: write tool_call event BEFORE running the tool
    policy_str = "allow" if decision.allowed else "deny"
    ctx.trace.write_event(
        step=step,
        state=ctx.state,
        event="tool_call",
        tool=name,
        args=args,
        policy=policy_str,
        reason=decision.reason,
    )

    # Step 5: if policy denied, raise PolicyDenied and do not run
    if not decision.allowed:
        raise PolicyDenied(tool=name, reason=decision.reason, rule=decision.rule)

    # Step 6: run the tool; on ordinary exception, write error and re-raise
    try:
        result = _invoke_tool(tool_fn, args)
    except KillRequested:
        ctx.trace.write_event(
            step=step,
            state=ctx.state,
            event="call_cancelled",
            tool=name,
            args={"reason": "kill switch"},
            policy="allow",
            reason="call cancelled by kill switch",
        )
        raise
    except Exception as e:
        ctx.trace.write_event(
            step=step,
            state=ctx.state,
            event="error",
            tool=name,
            result_summary=f"{type(e).__name__}: {e}",
            policy="n/a",
        )
        raise

    # Step 6b: if kill switch was latched during tool execution, discard result
    if ctx.latch is not None and ctx.latch.is_set():
        info = ctx.latch.read()
        source = info.get("source", "manual") if isinstance(info, dict) else "manual"
        ctx.trace.write_event(
            step=step,
            state=ctx.state,
            event="call_cancelled",
            tool=name,
            args={"reason": "kill switch"},
            policy="allow",
            reason="result discarded: kill switch latched",
        )
        raise KillRequested(source)

    # Step 7: write tool_result event and return
    res_str = str(result)
    if len(res_str) > 200:
        summary = res_str[:200] + "..."
    else:
        summary = res_str

    ctx.trace.write_event(
        step=step,
        state=ctx.state,
        event="tool_result",
        tool=name,
        args={},
        result_summary=summary,
        policy="n/a",
    )
    return result
