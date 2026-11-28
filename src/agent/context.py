"""Execution context representing the live state of a single agent run."""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent.config import Config
    from agent.trace import TraceWriter


class RunContext:
    """Stateful execution context for an agent run."""

    def __init__(
        self,
        run_id: str,
        config: "Config",
        trace: "TraceWriter",
        state: str = "DETECT",
        step: int = 0,
    ) -> None:
        self.run_id = run_id
        self.config = config
        self.trace = trace
        self.state = state
        self.step = step

    def next_step(self) -> int:
        """Increment step counter and return new value."""
        self.step += 1
        return self.step
