"""Explicit tracking state machine (spec §10)."""

from __future__ import annotations

from collections.abc import Callable

from ..models import TrackingState

S = TrackingState

ALLOWED_TRANSITIONS: dict[TrackingState, set[TrackingState]] = {
    S.IDLE: {S.SETUP},
    S.SETUP: {S.READY, S.IDLE},
    S.READY: {S.SETUP, S.BASELINING, S.IDLE},
    S.BASELINING: {S.TRACKING_GOOD, S.READY, S.SETUP, S.LOST, S.STOPPED},
    S.TRACKING_GOOD: {S.TRACKING_DEGRADED, S.LOST, S.BASELINING, S.STOPPED},
    S.TRACKING_DEGRADED: {S.TRACKING_GOOD, S.LOST, S.BASELINING, S.STOPPED},
    # LOST may recover (marker reacquisition) or be stopped/reset.
    S.LOST: {S.TRACKING_GOOD, S.TRACKING_DEGRADED, S.STOPPED, S.SETUP},
    S.STOPPED: {S.SETUP, S.IDLE},
}

TRACKING_STATES = {S.BASELINING, S.TRACKING_GOOD, S.TRACKING_DEGRADED, S.LOST}


class InvalidTransition(RuntimeError):
    pass


class TrackingStateMachine:
    def __init__(
        self,
        initial: TrackingState = TrackingState.IDLE,
        on_transition: Callable[[TrackingState, TrackingState], None] | None = None,
    ):
        self._state = initial
        self._on_transition = on_transition

    @property
    def state(self) -> TrackingState:
        return self._state

    def can(self, to: TrackingState) -> bool:
        return to in ALLOWED_TRANSITIONS[self._state]

    def transition(self, to: TrackingState) -> None:
        if to == self._state:
            return
        if not self.can(to):
            raise InvalidTransition(f"illegal transition {self._state.value} -> {to.value}")
        prev = self._state
        self._state = to
        if self._on_transition is not None:
            self._on_transition(prev, to)

    @property
    def in_session(self) -> bool:
        return self._state in TRACKING_STATES
