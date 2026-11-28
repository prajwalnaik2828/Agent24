"""Execution context representing the live state of a single agent run."""

from datetime import datetime, timezone
import time
from typing import TYPE_CHECKING, Any, Callable

from agent.errors import KillRequested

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
        started_at: float | None = None,
        waiting_seconds: float = 0.0,
        cost_usd: float = 0.0,
        clock: Callable[[], float] | None = None,
        now_fn: Callable[[], datetime] | None = None,
        latch: Any | None = None,
    ) -> None:
        self.run_id = run_id
        self.config = config
        self.trace = trace
        self.state = state
        self.step = step
        self.clock = clock if clock is not None else time.monotonic
        self.started_at = started_at if started_at is not None else self.clock()
        self.waiting_seconds = waiting_seconds
        self.cost_usd = cost_usd
        self.now_fn = now_fn if now_fn is not None else (lambda: datetime.now(timezone.utc))
        self.latch = latch

    def check_kill(self) -> None:
        """Check if kill switch latch is set and raise KillRequested if so."""
        if self.latch is not None and self.latch.is_set():
            info = self.latch.read()
            source = info.get("source", "manual") if isinstance(info, dict) else "manual"
            raise KillRequested(source)

    def next_step(self) -> int:
        """Increment step counter and return new value."""
        self.step += 1
        return self.step

    def active_seconds(self) -> float:
        """Active running time excluding human waiting time."""
        return max(0.0, self.clock() - self.started_at - self.waiting_seconds)
