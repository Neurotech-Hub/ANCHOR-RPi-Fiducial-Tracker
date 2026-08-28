"""State machine tests (spec §30.1): legal transitions and lost/degraded
behavior."""

import pytest

from headtrack.models import TrackingState as S
from headtrack.tracking.state_machine import (
    ALLOWED_TRANSITIONS,
    InvalidTransition,
    TrackingStateMachine,
)


def test_nominal_session_path():
    sm = TrackingStateMachine()
    for state in [S.SETUP, S.READY, S.BASELINING, S.TRACKING_GOOD,
                  S.TRACKING_DEGRADED, S.TRACKING_GOOD, S.STOPPED, S.SETUP]:
        sm.transition(state)
    assert sm.state == S.SETUP


def test_lost_and_reacquire():
    sm = TrackingStateMachine(initial=S.TRACKING_GOOD)
    sm.transition(S.TRACKING_DEGRADED)
    sm.transition(S.LOST)
    sm.transition(S.TRACKING_DEGRADED)  # reacquisition
    sm.transition(S.TRACKING_GOOD)
    assert sm.state == S.TRACKING_GOOD


def test_illegal_transitions_raise():
    sm = TrackingStateMachine()
    with pytest.raises(InvalidTransition):
        sm.transition(S.TRACKING_GOOD)  # IDLE -> TRACKING_GOOD
    sm.transition(S.SETUP)
    with pytest.raises(InvalidTransition):
        sm.transition(S.BASELINING)  # SETUP -> BASELINING (must pass READY)
    with pytest.raises(InvalidTransition):
        sm.transition(S.LOST)  # SETUP -> LOST


def test_rezero_path():
    sm = TrackingStateMachine(initial=S.TRACKING_GOOD)
    sm.transition(S.BASELINING)  # re-zero returns to baselining
    sm.transition(S.TRACKING_GOOD)
    assert sm.state == S.TRACKING_GOOD


def test_same_state_is_noop():
    events = []
    sm = TrackingStateMachine(on_transition=lambda a, b: events.append((a, b)))
    sm.transition(S.IDLE)
    assert events == []
    sm.transition(S.SETUP)
    assert events == [(S.IDLE, S.SETUP)]


def test_all_states_reachable():
    reachable = {S.IDLE}
    frontier = [S.IDLE]
    while frontier:
        current = frontier.pop()
        for nxt in ALLOWED_TRANSITIONS[current]:
            if nxt not in reachable:
                reachable.add(nxt)
                frontier.append(nxt)
    assert reachable == set(S)


def test_in_session_property():
    sm = TrackingStateMachine(initial=S.TRACKING_GOOD)
    assert sm.in_session
    sm.transition(S.STOPPED)
    assert not sm.in_session
