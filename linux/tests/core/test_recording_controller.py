"""
Tests for RecordingController: the full recording lifecycle without GLib.

The recorder is an injected fake whose stop() completes only when the test
says so, so the "still saving" window and every way a recording ends run
synchronously and deterministically.
"""

from pathlib import Path

from meeting_recorder.core.recording_controller import (
    Outcome,
    PendingRecording,
    RecordingController,
    make_job_label,
)
from meeting_recorder.core.state_machine import State


class FakeRecorder:
    def __init__(self, fail_start=False):
        self.fail_start = fail_start
        self.started = False
        self.paused = False
        self.on_error = None
        self.output_path = None
        self.stop_calls = []  # (on_done, keep)
        self.elapsed = 0

    def start(self):
        if self.fail_start:
            raise RuntimeError("no audio device")
        self.started = True

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def stop(self, on_done, keep=True):
        self.stop_calls.append((on_done, keep))

    def finish(self, audio="default", error=None):
        """Complete the pending stop as the real recorder would."""
        on_done, _keep = self.stop_calls[-1]
        on_done(self.output_path if audio == "default" else audio, error)


class Harness:
    def __init__(self, tmp_path, *, fail_start=False):
        self.recorder = FakeRecorder(fail_start=fail_start)
        self.changes = 0
        self.errors: list[str] = []
        self.finished: list[tuple[PendingRecording, Outcome]] = []
        self.tmp_path = tmp_path

        def factory(**kw):
            self.recorder.on_error = kw["on_error"]
            self.recorder.output_path = kw["output_path"]
            return self.recorder

        self.controller = RecordingController(
            on_change=self._changed,
            on_error=self.errors.append,
            on_finished=lambda p, o: self.finished.append((p, o)),
            recorder_factory=factory,
        )

    def _changed(self):
        self.changes += 1

    def start(self, mode="headphones", title=None):
        cfg = {"output_folder": str(self.tmp_path), "recording_quality": "high"}
        self.controller.start(cfg, mode, title)


class TestMakeJobLabel:
    def test_time_part_only(self):
        assert make_job_label(Path("/m/2026-07-02_10-30/rec.mp3"), None) == "2026-07-02_10-30"

    def test_time_part_with_title(self):
        assert make_job_label(Path("/m/10-30/rec.mp3"), "standup") == "10-30 standup"


class TestStart:
    def test_happy_path_reaches_recording(self, tmp_path):
        h = Harness(tmp_path)
        h.start(mode="speaker")
        assert h.recorder.started
        assert h.controller.state is State.RECORDING
        assert h.controller.mode == "speaker"
        assert h.errors == []

    def test_recorder_start_failure_reports_and_stays_idle(self, tmp_path):
        h = Harness(tmp_path, fail_start=True)
        h.start()
        assert h.controller.state is State.IDLE
        assert h.errors == ["no audio device"]

    def test_failed_start_leaves_no_empty_meeting_folder(self, tmp_path):
        h = Harness(tmp_path, fail_start=True)
        h.start()
        assert list(tmp_path.iterdir()) == []

    def test_start_ignored_while_recording(self, tmp_path):
        h = Harness(tmp_path)
        h.start()
        changes = h.changes
        h.start()  # second click
        assert h.changes == changes

    def test_elapsed_comes_from_the_recorder(self, tmp_path):
        h = Harness(tmp_path)
        assert h.controller.elapsed == 0
        h.start()
        h.recorder.elapsed = 42
        assert h.controller.elapsed == 42


class TestPauseResume:
    def test_pause_and_resume(self, tmp_path):
        h = Harness(tmp_path)
        h.start()
        h.controller.pause()
        assert h.controller.state is State.PAUSED
        assert h.recorder.paused
        h.controller.resume()
        assert h.controller.state is State.RECORDING
        assert not h.recorder.paused

    def test_pause_ignored_when_idle(self, tmp_path):
        h = Harness(tmp_path)
        h.controller.pause()
        assert h.controller.state is State.IDLE


class TestFinish:
    def test_stop_finishes_with_process_once_audio_is_written(self, tmp_path):
        h = Harness(tmp_path)
        h.start(title="standup")
        h.controller.stop()

        assert h.controller.state is State.IDLE
        assert h.controller.saving
        assert h.finished == []
        assert h.recorder.stop_calls[0][1] is True  # keep the audio

        h.recorder.finish()
        assert not h.controller.saving
        pending, outcome = h.finished[0]
        assert outcome is Outcome.PROCESS
        assert pending.label.endswith("standup")

    def test_cancel_and_save_keeps_audio(self, tmp_path):
        h = Harness(tmp_path)
        h.start()
        h.controller.cancel_and_save()
        h.recorder.finish()
        assert h.finished[0][1] is Outcome.SAVE

    def test_cancel_and_discard_asks_recorder_to_delete(self, tmp_path):
        h = Harness(tmp_path)
        h.start()
        h.controller.cancel_and_discard()
        assert h.recorder.stop_calls[0][1] is False
        h.recorder.finish(audio=None)
        assert h.finished[0][1] is Outcome.DISCARD

    def test_stop_from_paused(self, tmp_path):
        h = Harness(tmp_path)
        h.start()
        h.controller.pause()
        h.controller.stop()
        h.recorder.finish()
        assert h.finished[0][1] is Outcome.PROCESS

    def test_stop_ignored_when_idle(self, tmp_path):
        h = Harness(tmp_path)
        h.controller.stop()
        assert h.recorder.stop_calls == []

    def test_save_error_is_reported_and_nothing_is_processed(self, tmp_path):
        h = Harness(tmp_path)
        h.start()
        h.controller.stop()
        h.recorder.finish(audio=None, error="No audio was recorded.")
        assert h.errors == ["No audio was recorded."]
        assert h.finished == []
        assert not h.controller.saving

    def test_a_new_recording_can_start_while_the_last_one_saves(self, tmp_path):
        h = Harness(tmp_path)
        h.start(title="first")
        first = h.recorder
        h.controller.stop()

        h.recorder = FakeRecorder()
        h.start(title="second")
        assert h.controller.state is State.RECORDING

        first.finish()
        assert h.finished[0][0].label.endswith("first")
        assert h.controller.state is State.RECORDING


class TestRecorderFailure:
    def test_ffmpeg_dying_keeps_and_processes_the_audio(self, tmp_path):
        h = Harness(tmp_path)
        h.start()
        h.recorder.on_error("ffmpeg exited unexpectedly (code 1)")

        assert h.controller.state is State.IDLE
        assert "ffmpeg exited unexpectedly" in h.errors[0]
        assert h.recorder.stop_calls[0][1] is True
        h.recorder.finish()
        assert h.finished[0][1] is Outcome.PROCESS

    def test_late_error_after_stop_is_ignored(self, tmp_path):
        h = Harness(tmp_path)
        h.start()
        h.controller.stop()
        h.recorder.on_error("late")
        assert h.errors == []
        assert len(h.recorder.stop_calls) == 1
