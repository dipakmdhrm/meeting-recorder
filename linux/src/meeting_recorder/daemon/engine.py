"""
The GTK-free recording engine that lives in the daemon.

This is the recording/job/pipeline logic lifted out of ``ui/main_window.py`` so
it can run without a display. It owns the ``RecordingController`` and
``JobManager`` and runs each AI job in a short-lived processing child. Instead
of touching GTK widgets it keeps a plain snapshot (state, status, timer, jobs)
and fires ``on_change`` whenever it mutates. The daemon wires that callback to
the tray and to the D-Bus service, so the tray and the (separate) window
process both render the same state.

The optional processing countdown lives here, not in the recording: a stopped
recording becomes a job whose processor launches after ``COUNTDOWN_SECONDS``,
shown as the job's status text with the usual Cancel button. Older windows
render that unchanged, and a new recording can start while it counts down.

Everything runs on the GLib main loop (the recorder and the processing children
report there), so all state and job mutation happens on the main thread.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from pathlib import Path

from ..config import settings
from ..core.job import Job, JobStatus
from ..core.job_manager import JobManager
from ..core.recording_controller import Outcome, PendingRecording, RecordingController
from ..core.state_machine import State
from ..core.wire import job_to_dict, snapshot_to_json

logger = logging.getLogger(__name__)

COUNTDOWN_SECONDS = 5

_STATE_NAMES = {
    State.IDLE: "idle",
    State.RECORDING: "recording",
    State.PAUSED: "paused",
}

_NOTICES = {
    Outcome.PROCESS: "",
    Outcome.SAVE: "Recording saved (no transcription).",
    Outcome.DISCARD: "Recording discarded.",
}


def status_text(state: State, mode: str, saving: bool, notice: str) -> str:
    """The status line under the recorder controls. Pure."""
    if state is State.RECORDING:
        mode_label = "headphones" if mode == "headphones" else "speaker"
        return f"Recording… ({mode_label} mode)"
    if state is State.PAUSED:
        return "Paused"
    if saving:
        return "Saving recording…"
    return notice or "Ready to record"


def countdown_text(remaining: int) -> str:
    return f"Starting transcription in {remaining}s…"


def _glib_schedule_tick(interval_ms: int, callback: Callable[[], bool]) -> None:
    from gi.repository import GLib

    GLib.timeout_add(interval_ms, callback)


class Engine:
    """Headless owner of the recording lifecycle and processing queue."""

    def __init__(
        self,
        *,
        on_change: Callable[[], None],
        on_error: Callable[[str], None],
        on_output: Callable[[str], None],
        job_manager: JobManager | None = None,
        controller_factory: Callable[..., RecordingController] | None = None,
        processor_launcher: object | None = None,
        schedule_tick: Callable[[int, Callable[[], bool]], None] | None = None,
    ) -> None:
        self._on_change = on_change
        self._on_error_cb = on_error
        self._on_output = on_output
        self._schedule_tick = schedule_tick or _glib_schedule_tick

        # Outcome of the last recording ("Recording discarded."), cleared on start.
        self._notice = ""
        self._ticking = False
        self._last_elapsed = 0
        # job_id -> seconds left before its processor launches.
        self._countdowns: dict[int, int] = {}
        self._pending_title: str | None = None
        # Set by prepare_quit(); called once no recording is left to save.
        self._quit_waiter: Callable[[], None] | None = None
        self._job_status_text: dict[int, str] = {}
        # Estimated AI cost per job ("$0.04 est."), reported by the processor
        # child; transient like the status text (restored jobs have none).
        self._job_cost_text: dict[int, str] = {}
        # Each processing job runs in a short-lived child process so the heavy
        # Gemini/Whisper stack never accumulates in the daemon. Tracked by
        # job_id so a cancel can kill the child. Launcher is injectable for tests.
        self._processor_launcher = processor_launcher
        self._processors: dict[int, object] = {}

        # controller_factory / job_manager are injectable so the engine is
        # unit-testable headless (fake controller + temp JobManager).
        factory = controller_factory or RecordingController
        self._controller = factory(
            on_change=self._on_controller_change,
            on_error=self._emit_error,
            on_finished=self._on_recording_finished,
        )
        self._job_manager = job_manager or JobManager()

    # ------------------------------------------------------------------
    # Snapshot / query surface (read by the tray and the D-Bus service)
    # ------------------------------------------------------------------

    @property
    def state(self) -> State:
        return self._controller.state

    @property
    def saving(self) -> bool:
        return self._controller.saving

    def state_name(self) -> str:
        return _STATE_NAMES.get(self._controller.state, "idle")

    def processing_jobs(self) -> list[Job]:
        return [
            j
            for j in self._job_manager.jobs
            if j.status is JobStatus.PROCESSING and not j.cancelled
        ]

    def snapshot_json(self) -> str:
        ctrl = self._controller
        status = status_text(ctrl.state, ctrl.mode, ctrl.saving, self._notice)
        job_dicts = [
            job_to_dict(j, self._job_status_text.get(j.job_id), self._job_cost_text.get(j.job_id))
            for j in self._job_manager.jobs
        ]
        # The wire keeps its "countdown" field for older windows; it is always 0
        # now that the countdown is a job.
        return snapshot_to_json(self.state_name(), status, ctrl.elapsed, 0, job_dicts)

    def restore_persisted_jobs(self) -> None:
        """Re-offer jobs from the previous session (crash/quit recovery)."""
        for _ in self._job_manager.load_persisted():
            pass
        self._changed()

    # ------------------------------------------------------------------
    # Recording commands (main-thread only)
    # ------------------------------------------------------------------

    def start_recording(self, mode: str) -> None:
        if self._controller.state != State.IDLE:
            return
        cfg = settings.load()
        key_missing = settings.api_key_error(cfg)
        if key_missing:
            self._emit_error(key_missing)
            return
        # The window sends SetTitle right before StartRecording; the tray sends no
        # title. Consume it so a later tray start doesn't reuse an old title.
        title, self._pending_title = self._pending_title, None
        self._controller.start(cfg, mode, title)

    def set_title(self, title: str | None) -> None:
        self._pending_title = title or None

    def pause(self) -> None:
        self._controller.pause()

    def resume(self) -> None:
        self._controller.resume()

    def stop(self) -> None:
        self._controller.stop()

    def cancel_countdown(self) -> None:
        """Cancel the newest job still counting down (the D-Bus CancelCountdown
        method, kept for windows from before the countdown became a job)."""
        if self._countdowns:
            self.cancel_job(max(self._countdowns))

    def cancel_and_save(self) -> None:
        self._controller.cancel_and_save()

    def cancel_and_discard(self) -> None:
        self._controller.cancel_and_discard()

    def prepare_quit(self, on_ready: Callable[[], None]) -> None:
        """Stop any active recording, keeping the audio, and call ``on_ready``
        once nothing is left to save. Jobs still counting down are not started;
        they come back as interrupted jobs with Retry."""
        self._quit_waiter = on_ready
        self._countdowns.clear()
        self._controller.cancel_and_save()
        self._check_quit_ready()

    # ------------------------------------------------------------------
    # Job creation from the window (paths already resolved UI-side)
    # ------------------------------------------------------------------

    def import_existing(
        self, audio_path: str, transcript_path: str, notes_path: str, label: str
    ) -> None:
        """Process an existing audio file already resolved to meeting paths."""
        job = self._job_manager.create(
            audio_path=Path(audio_path),
            transcript_path=Path(transcript_path),
            notes_path=Path(notes_path),
            label=label,
        )
        self._changed()
        self._launch_processor(job)

    def summarize_meeting(
        self, audio_path: str, transcript_path: str, notes_path: str, label: str
    ) -> str | None:
        """Process a library meeting; returns an error string or None on success."""
        audio = Path(audio_path)
        if any(
            j.audio_path == audio and j.status is JobStatus.PROCESSING
            for j in self._job_manager.jobs
        ):
            return "This meeting is already being processed."
        job = self._job_manager.create(
            audio_path=audio,
            transcript_path=Path(transcript_path),
            notes_path=Path(notes_path),
            label=label,
        )
        self._changed()
        self._launch_processor(job)
        return None

    # ------------------------------------------------------------------
    # Job row actions
    # ------------------------------------------------------------------

    def cancel_job(self, job_id: int) -> None:
        job = self._find_job(job_id)
        if not job:
            return
        job.cancelled = True
        self._countdowns.pop(job_id, None)
        # Kill the processing child if one is running for this job.
        handle = self._processors.pop(job_id, None)
        if handle is not None:
            handle.cancel()
        self.dismiss_job(job_id)
        logger.info("Job %d cancelled by user", job_id)

    def retry_job(self, job_id: int) -> None:
        job = self._find_job(job_id)
        if not job:
            return
        job.cancelled = False
        self._job_manager.mark_processing(job)
        self._changed()
        self._launch_processor(job)

    def dismiss_job(self, job_id: int) -> None:
        job = self._find_job(job_id)
        if not job:
            return
        self._job_manager.remove(job)
        self._job_status_text.pop(job_id, None)
        self._job_cost_text.pop(job_id, None)
        self._changed()

    def job_folder(self, job_id: int) -> str | None:
        job = self._find_job(job_id)
        if job and job.audio_path:
            return str(job.audio_path.parent)
        return None

    # ------------------------------------------------------------------
    # Controller callbacks (main-thread)
    # ------------------------------------------------------------------

    def _on_controller_change(self) -> None:
        if self._controller.state is State.RECORDING:
            self._notice = ""
        self._start_ticking()
        self._changed()
        self._check_quit_ready()

    def _on_recording_finished(self, pending: PendingRecording, outcome: Outcome) -> None:
        self._notice = _NOTICES[outcome]
        if outcome is Outcome.SAVE:
            self._on_recording_saved(pending)
        if outcome is Outcome.PROCESS:
            self._queue_recording(pending)
        self._changed()
        self._check_quit_ready()

    def _queue_recording(self, pending: PendingRecording) -> None:
        job = self._job_manager.create(
            audio_path=pending.audio_path,
            transcript_path=pending.transcript_path,
            notes_path=pending.notes_path,
            label=pending.label,
        )
        if self._quit_waiter is not None:
            return  # quitting: restored next start as an interrupted job with Retry
        if not settings.load().get("processing_countdown_enabled", False):
            self._launch_processor(job)
            return
        self._countdowns[job.job_id] = COUNTDOWN_SECONDS
        self._job_status_text[job.job_id] = countdown_text(COUNTDOWN_SECONDS)
        self._schedule_tick(1000, lambda: self._countdown_tick(job))

    def _countdown_tick(self, job: Job) -> bool:
        remaining = self._countdowns.get(job.job_id)
        if remaining is None:
            return False  # cancelled
        remaining -= 1
        if remaining > 0:
            self._countdowns[job.job_id] = remaining
            self._set_job_status_text(job.job_id, countdown_text(remaining))
            return True
        del self._countdowns[job.job_id]
        self._launch_processor(job)
        return False

    def _check_quit_ready(self) -> None:
        if self._quit_waiter is None:
            return
        if self._controller.state is not State.IDLE or self._controller.saving:
            return
        waiter, self._quit_waiter = self._quit_waiter, None
        waiter()

    def _on_recording_saved(self, pending: PendingRecording) -> None:
        paths = []
        if pending.transcript_path and pending.transcript_path.exists():
            paths.append(f"Transcript: {pending.transcript_path}")
        if pending.notes_path and pending.notes_path.exists():
            paths.append(f"Notes: {pending.notes_path}")
        if pending.audio_path and pending.audio_path.exists():
            paths.append(f"Audio: {pending.audio_path}")
        if paths:
            self._on_output("\n".join(paths))

    # --- elapsed-time refresh while recording ---

    def _start_ticking(self) -> None:
        if self._ticking or self._controller.state is State.IDLE:
            return
        self._ticking = True
        self._schedule_tick(1000, self._tick)

    def _tick(self) -> bool:
        if self._controller.state is State.IDLE:
            self._ticking = False
            return False
        elapsed = self._controller.elapsed
        if elapsed != self._last_elapsed:
            self._last_elapsed = elapsed
            self._changed()
        return True

    # ------------------------------------------------------------------
    # Pipeline — runs in a short-lived child process (memory isolation)
    # ------------------------------------------------------------------

    def _launch_processor(self, job: Job) -> None:
        if job.cancelled:
            return
        # A retry starts a fresh run; its cost replaces the previous one.
        self._job_cost_text.pop(job.job_id, None)
        self._set_job_status_text(job.job_id, "Transcribing…")
        handle = self._launcher().launch(
            str(job.audio_path),
            str(job.transcript_path),
            str(job.notes_path),
            on_status=lambda msg, jid=job.job_id: self._set_job_status_text(jid, msg),
            on_done=lambda paths, j=job: self._on_processing_done(j, paths),
            on_error=lambda msg, j=job: self._on_processing_error(j, msg),
            on_usage=lambda totals, jid=job.job_id: self._set_job_cost(jid, totals),
        )
        self._processors[job.job_id] = handle

    def _launcher(self):
        # Built lazily (imports Gio) so the engine module stays importable
        # headless; tests inject a fake via the constructor.
        if self._processor_launcher is None:
            from .processor import ProcessorLauncher

            self._processor_launcher = ProcessorLauncher()
        return self._processor_launcher

    def _on_processing_done(self, job: Job, paths) -> None:
        self._processors.pop(job.job_id, None)
        if job.cancelled:
            return
        # Child returns [audio, transcript, notes] as strings/None; auto-title
        # may have moved the meeting directory, so adopt the returned paths.
        audio_path, transcript_path, notes_path = (paths + [None, None, None])[:3]
        if audio_path:
            job.audio_path = Path(audio_path)
        if transcript_path:
            job.transcript_path = Path(transcript_path)
        if notes_path:
            job.notes_path = Path(notes_path)
        self._job_manager.persist()
        self._job_manager.mark_done(job)
        self._job_status_text.pop(job.job_id, None)
        self._changed()
        self._notify_complete(job)

    def _on_processing_error(self, job: Job, msg: str) -> None:
        self._processors.pop(job.job_id, None)
        if job.cancelled:
            return
        self._job_manager.mark_error(job, msg)
        self._changed()

    def _set_job_cost(self, job_id: int, totals: dict) -> None:
        from ..processing.usage import UsageTotals, totals_cost_text

        text = totals_cost_text(UsageTotals.from_dict(totals))
        if not text:
            return
        self._job_cost_text[job_id] = text
        self._changed()

    def _set_job_status_text(self, job_id: int, msg: str) -> None:
        self._job_status_text[job_id] = msg
        self._changed()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _find_job(self, job_id: int) -> Job | None:
        for j in self._job_manager.jobs:
            if j.job_id == job_id:
                return j
        return None

    def _notify_complete(self, job: Job) -> None:
        from ..ui.notifications import notify

        body_parts = []
        if job.transcript_path:
            body_parts.append(str(job.transcript_path))
        if job.notes_path:
            body_parts.append(str(job.notes_path))
        notify(
            summary="Meeting Recorded",
            body="\n".join(body_parts) if body_parts else "Processing complete.",
        )

    def _emit_error(self, msg: str) -> None:
        logger.error("Engine error: %s", msg)
        self._on_error_cb(msg)

    def _changed(self) -> None:
        try:
            self._on_change()
        except Exception:  # never let a listener break the engine
            logger.exception("Engine on_change listener failed")

    @staticmethod
    def output_folder() -> str:
        cfg = settings.load()
        return os.path.expanduser(cfg.get("output_folder", "~/meetings"))
