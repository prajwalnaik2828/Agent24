"""Policy engine stub enforcing tool permissions and guardrails."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from agent.context import RunContext


@dataclass(frozen=True)
class PolicyDecision:
    """Decision outcome returned by policy evaluation."""
    allowed: bool
    reason: str
    rule: str


def check(tool: str, args: dict[str, Any] | None, ctx: "RunContext") -> PolicyDecision:
    """Evaluate tool call against safety policies (Phase 0 stub)."""
    return PolicyDecision(
        allowed=True,
        reason="phase0-stub: allow all",
        rule="STUB",
    )
