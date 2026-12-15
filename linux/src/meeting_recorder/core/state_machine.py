"""
The recording lifecycle state machine, extracted from the main window so the
legal transitions are explicit and unit-tested instead of implied by button
guard clauses scattered through the UI.

State -> what the user can do:

- IDLE:       start recording (-> RECORDING)
- RECORDING:  pause (-> PAUSED), stop/cancel/cancel-save (-> IDLE)
- PAUSED:     resume (-> RECORDING), stop/cancel/cancel-save (-> IDLE)

The optional countdown before processing is a job in the engine's queue, not a
recording state, so a new recording can start while it runs.

Self-transitions are legal everywhere.
"""

from __future__ import annotations

from enum import Enum, auto


class State(Enum):
    IDLE = auto()
    RECORDING = auto()
    PAUSED = auto()


_ALLOWED: dict[State, frozenset[State]] = {
    State.IDLE: frozenset({State.RECORDING}),
    State.RECORDING: frozenset({State.PAUSED, State.IDLE}),
    State.PAUSED: frozenset({State.RECORDING, State.IDLE}),
}


def can_transition(current: State, new: State) -> bool:
    """True if moving from *current* to *new* is a legal lifecycle transition."""
    if current == new:
        return True
    return new in _ALLOWED[current]
