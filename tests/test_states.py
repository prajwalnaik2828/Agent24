"""Tests for state enum, terminal sets, and state transition assertions."""

import pytest

from agent.errors import IllegalTransition
from agent.states import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATES,
    State,
    assert_transition,
)


def test_fourteen_states_exist():
    # Proves: The State enum defines exactly 14 members with matching values.
    expected = {
        "DETECT",
        "EXTRACT",
        "VALIDATE",
        "COMPARE",
        "SEARCH",
        "PREPARE",
        "AWAIT_APPROVAL",
        "SUBMIT",
        "DONE",
        "QUARANTINED",
        "FAILED",
        "STOPPED",
        "EXPIRED",
        "DENIED",
    }
    actual = {s.value for s in State}
    assert actual == expected
    assert len(State) == 14


def test_terminal_states_set():
    # Proves: TERMINAL_STATES contains exactly DONE, QUARANTINED, FAILED, STOPPED, EXPIRED, and DENIED.
    expected = {
        State.DONE,
        State.QUARANTINED,
        State.FAILED,
        State.STOPPED,
        State.EXPIRED,
        State.DENIED,
    }
    assert TERMINAL_STATES == expected


def test_transition_table_matches_specification():
    # Proves: ALLOWED_TRANSITIONS matches the specification exactly.
    expected_table = {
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
    assert ALLOWED_TRANSITIONS == expected_table


def test_stopped_reachable_from_all_non_terminal_states():
    # Proves: STOPPED is reachable from every non-terminal state.
    non_terminals = set(State) - TERMINAL_STATES
    for s in non_terminals:
        assert State.STOPPED in ALLOWED_TRANSITIONS[s]


def test_terminal_states_have_no_transitions():
    # Proves: Terminal states have no outbound transitions.
    for term in TERMINAL_STATES:
        assert ALLOWED_TRANSITIONS[term] == set()


def test_detect_to_failed_transition_allowed():
    # Proves: DETECT -> FAILED is an allowed transition in Phase 2.
    assert_transition(State.DETECT, State.FAILED)


def test_extract_to_quarantined_illegal_raises_exact_message():
    # Proves: Transition from EXTRACT to QUARANTINED is forbidden and raises exact message.
    with pytest.raises(IllegalTransition) as exc_info:
        assert_transition(State.EXTRACT, State.QUARANTINED)
    assert str(exc_info.value) == "illegal transition EXTRACT -> QUARANTINED"


def test_prepare_to_submit_illegal():
    # Proves: Transition directly from PREPARE to SUBMIT is forbidden.
    with pytest.raises(IllegalTransition):
        assert_transition(State.PREPARE, State.SUBMIT)
