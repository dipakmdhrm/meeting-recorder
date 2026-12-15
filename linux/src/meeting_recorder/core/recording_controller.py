"""
Headless orchestration of the recording lifecycle.

The controller owns the Recorder instance and the authoritative lifecycle
State; the engine renders it and forwards commands. Every way a recording ends
(stop, cancel and keep, cancel and discard, ffmpeg dying) goes through
``_finish`` with an ``Outcome``, and ``on_finished`` fires once the recorder has
written (or deleted) the audio, so what follows always sees the complete file.
What happens next, such as the optional processing countdown, belongs to the
engine's job queue, not to the recording.

The recorder factory is injected, so the lifecycle is unit-tested without
GLib or ffmpeg. All methods and callbacks are main-thread only.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from ..config.defaults import RECORDING_QUALITIES
from ..utils.filename import output_paths
from .state_machine import State, can_transition

logger = logging.getLogger(__name__)


class Outcome(Enum):
    PROCESS = "process"  # transcribe and summarize
    SAVE = "save"  # keep the audio, skip processing
    DISCARD = "discard"  # delete the audio


@dataclass
class PendingRecording:
    """Paths and label of a recording that is stopping / about to be processed."""

    audio_path: Path
    transcript_path: Path
    notes_path: Path
    label: str


def make_job_label(audio_path: Path, title: str | None) -> str:
    """Human label for a job row: the meeting dir's time part plus the title."""
    time_part = audio_path.parent.name if audio_path else "recording"
    return f"{time_part} {title}".strip() if title else time_part


def _default_recorder_factory(**kwargs: Any) -> Any:
    from ..audio.recorder import Recorder

    return Recorder(**kwargs)


class RecordingController:
    """Owns start/pause/resume and the ways a recording ends."""

    def __init__(
        self,
        *,
        on_change: Callable[[], None],
        on_error: Callable[[str], None],
        on_finished: Callable[[PendingRecording, Outcome], None],
        recorder_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._on_change = on_change
        self._on_error = on_error
        self._on_finished = on_finished
        self._recorder_factory = recorder_factory or _default_recorder_factory

        self._state = State.IDLE
        self._mode = "headphones"
        self._recorder: Any | None = None
        self._pending: PendingRecording | None = None
        # Recordings stopped but still being written (segments joined).
        self._saving = 0

    # ------------------------------------------------------------------

    @property
    def state(self) -> State:
        return self._state

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def elapsed(self) -> int:
        return self._recorder.elapsed if self._recorder is not None else 0

    @property
    def saving(self) -> bool:
        return self._saving > 0

    def start(self, cfg: dict[str, Any], mode: str, title: str | None) -> None:
        """Start a recording. Emits on_error instead of raising."""
        if self._state != State.IDLE:
            return

        audio, transcript, notes = output_paths(cfg.get("output_folder", "~/meetings"), title)
        q_key = cfg.get("recording_quality", "high")
        _, quality = RECORDING_QUALITIES.get(q_key, RECORDING_QUALITIES["high"])
        recorder = self._recorder_factory(
            output_path=audio, mode=mode, quality=quality, on_error=self._on_recorder_error
        )
        try:
            recorder.start()
        except Exception as exc:
            _remove_if_empty(audio.parent)
            self._on_error(str(exc))
            return

        self._recorder = recorder
        self._mode = mode
        self._pending = PendingRecording(audio, transcript, notes, make_job_label(audio, title))
        self._set_state(State.RECORDING)

    def pause(self) -> None:
        if self._state != State.RECORDING or self._recorder is None:
            return
        self._recorder.pause()
        self._set_state(State.PAUSED)

    def resume(self) -> None:
        if self._state != State.PAUSED or self._recorder is None:
            return
        self._recorder.resume()
        self._set_state(State.RECORDING)

    def stop(self) -> None:
        self._finish(Outcome.PROCESS)

    def cancel_and_save(self) -> None:
        self._finish(Outcome.SAVE)

    def cancel_and_discard(self) -> None:
        self._finish(Outcome.DISCARD)

    # ------------------------------------------------------------------

    def _finish(self, outcome: Outcome) -> None:
        if self._state not in (State.RECORDING, State.PAUSED) or self._recorder is None:
            return
        recorder, self._recorder = self._recorder, None
        pending, self._pending = self._pending, None
        assert pending is not None
        self._saving += 1
        self._set_state(State.IDLE)

        def done(audio: Path | None, error: str | None) -> None:
            self._saving -= 1
            if error:
                self._on_error(error)
            if audio is None and outcome is not Outcome.DISCARD:
                self._on_change()  # nothing was saved; just refresh the status
                return
            self._on_finished(pending, outcome)

        recorder.stop(done, keep=outcome is not Outcome.DISCARD)

    def _on_recorder_error(self, msg: str) -> None:
        # ffmpeg died mid-recording (device unplugged, audio server restart):
        # keep and process what was recorded instead of dropping it.
        if self._state not in (State.RECORDING, State.PAUSED):
            return
        self._on_error(f"Recording stopped: {msg}. The audio recorded so far was kept.")
        self._finish(Outcome.PROCESS)

    def _set_state(self, new_state: State) -> None:
        if not can_transition(self._state, new_state):
            logger.error("Illegal state transition %s -> %s", self._state.name, new_state.name)
        self._state = new_state
        self._on_change()


def _remove_if_empty(directory: Path) -> None:
    try:
        directory.rmdir()
    except OSError:
        pass  # not empty, or already gone
