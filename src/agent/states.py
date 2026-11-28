"""State machine definitions and transition validation."""

from enum import Enum
from typing import Dict, Set

from agent.errors import IllegalTransition


class State(str, Enum):
    """Pipeline states for Renewal Auditor."""
    DETECT = "DETECT"
    EXTRACT = "EXTRACT"
    VALIDATE = "VALIDATE"
    COMPARE = "COMPARE"
    SEARCH = "SEARCH"
    PREPARE = "PREPARE"
    AWAIT_APPROVAL = "AWAIT_APPROVAL"
    SUBMIT = "SUBMIT"
    DONE = "DONE"
    QUARANTINED = "QUARANTINED"
    FAILED = "FAILED"
    STOPPED = "STOPPED"
    EXPIRED = "EXPIRED"
    DENIED = "DENIED"


TERMINAL_STATES: Set[State] = {
    State.DONE,
    State.QUARANTINED,
    State.FAILED,
    State.STOPPED,
    State.EXPIRED,
    State.DENIED,
}

ALLOWED_TRANSITIONS: Dict[State, Set[State]] = {
    State.DETECT: {State.EXTRACT, State.QUARANTINED, State.FAILED, State.STOPPED},
    State.EXTRACT: {State.VALIDATE, State.FAILED, State.STOPPED},
    State.VALIDATE: {State.COMPARE, State.QUARANTINED, State.FAILED, State.STOPPED},
    State.COMPARE: {State.SEARCH, State.DONE, State.FAILED, State.STOPPED},
    State.SEARCH: {State.PREPARE, State.DONE, State.FAILED, State.STOPPED},
    State.PREPARE: {State.AWAIT_APPROVAL, State.FAILED, State.STOPPED},
    State.AWAIT_APPROVAL: {State.SUBMIT, State.DENIED, State.EXPIRED, State.STOPPED, State.FAILED},
    State.SUBMIT: {State.DONE, State.FAILED, State.STOPPED},
    State.DONE: set(),
    State.QUARANTINED: set(),
    State.FAILED: set(),
    State.STOPPED: set(),
    State.EXPIRED: set(),
    State.DENIED: set(),
}


def assert_transition(current: str | State, new: str | State) -> None:
    """Validate that transition from current state to new state is allowed."""
    cur_state = State(current) if not isinstance(current, State) else current
    new_state = State(new) if not isinstance(new, State) else new

    allowed = ALLOWED_TRANSITIONS.get(cur_state, set())
    if new_state not in allowed:
        raise IllegalTransition(f"illegal transition {cur_state.value} -> {new_state.value}")
