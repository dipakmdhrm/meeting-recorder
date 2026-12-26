"""
Headless tests for the daemon Engine.

The RecordingController is replaced with a fake (so no recorder/GLib), the
timer with a hand-pumped ticker, the processor launcher with a fake, and
JobManager with a temp-dir instance. This covers the snapshot/job logic: state
naming and status text, the processing countdown as a job, job-status-text
tracking, the job-row actions, quitting, and the API-key / duplicate guards.
"""

import json
from pathlib import Path

import pytest

from meeting_recorder.core.job import JobStatus
from meeting_recorder.core.job_manager import JobManager
from meeting_recorder.core.recording_controller import Outcome, PendingRecording
from meeting_recorder.core.state_machine import State
from meeting_recorder.daemon.engine import Engine, status_text


class FakeController:
    def __init__(self, **callbacks):
        self.cb = callbacks
        self.state = State.IDLE
        self.mode = "headphones"
        self.elapsed = 0
        self.saving = False
        self.calls = []
        self.started_with = None

    def start(self, cfg, mode, title):
        self.started_with = (mode, title)
        self.mode = mode
        self._set(State.RECORDING)

    def _set(self, state, saving=False):
        self.state = state
        self.saving = saving
        self.cb["on_change"]()

    def pause(self):
        self.calls.append("pause")

    def resume(self):
        self.calls.append("resume")

    def stop(self):
        self.calls.append("stop")

    def cancel_and_save(self):
        self.calls.append("cancel_and_save")
        if self.state is not State.IDLE:
            self._set(State.IDLE, saving=True)

    def cancel_and_discard(self):
        self.calls.append("cancel_and_discard")

    def finish(self, pending, outcome):
        """The recorder has finished writing: report it like the real one."""
        self.saving = False
        self.cb["on_finished"](pending, outcome)


class ManualTicker:
    """Captures scheduled callbacks so tests can fire them by hand."""

    def __init__(self):
        self.callbacks = []

    def __call__(self, _interval_ms, callback):
        self.callbacks.append(callback)

    def pump(self):
        """Fire every live callback once, dropping those that return False."""
        self.callbacks = [cb for cb in list(self.callbacks) if cb()]


class FakeProcessorHandle:
    def __init__(self):
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class FakeLauncher:
    """Captures processor launches (and callbacks) without spawning a child."""

    def __init__(self):
        self.launches = []

    def launch(self, audio, transcript, notes, *, on_status, on_done, on_error, on_usage=None):
        handle = FakeProcessorHandle()
        self.launches.append(
            {
                "audio": audio,
                "on_status": on_status,
                "on_done": on_done,
                "on_error": on_error,
                "on_usage": on_usage,
                "handle": handle,
            }
        )
        return handle


@pytest.fixture
def engine(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    changes = {"n": 0}
    errors = []
    outputs = []
    ctrl_holder = {}
    launcher = FakeLauncher()
    ticker = ManualTicker()
    cfg = {"output_folder": "~/m", "processing_countdown_enabled": False}
    monkeypatch.setattr("meeting_recorder.daemon.engine.settings.load", lambda: dict(cfg))
    monkeypatch.setattr("meeting_recorder.daemon.engine.settings.api_key_error", lambda cfg: None)

    def factory(**cb):
        ctrl_holder["ctrl"] = FakeController(**cb)
        return ctrl_holder["ctrl"]

    eng = Engine(
        on_change=lambda: changes.__setitem__("n", changes["n"] + 1),
        on_error=errors.append,
        on_output=outputs.append,
        job_manager=JobManager(),
        controller_factory=factory,
        processor_launcher=launcher,
        schedule_tick=ticker,
    )
    eng._test = {
        "changes": changes,
        "errors": errors,
        "outputs": outputs,
        "ctrl": ctrl_holder,
        "launcher": launcher,
        "ticker": ticker,
        "cfg": cfg,
    }
    return eng


def _paths(tmp, name="10-00"):
    d = tmp / name
    d.mkdir(parents=True, exist_ok=True)
    return str(d / "recording.mp3"), str(d / "transcript.md"), str(d / "notes.md")


def _pending(tmp_path, label="10-00 standup"):
    a, t, n = _paths(tmp_path)
    return PendingRecording(Path(a), Path(t), Path(n), label)


def test_committed_recording_launches_processing(engine, tmp_path):
    a, _t, _n = _paths(tmp_path)
    engine._test["ctrl"]["ctrl"].finish(_pending(tmp_path), Outcome.PROCESS)

    launches = engine._test["launcher"].launches
    assert [launch["audio"] for launch in launches] == [a]
    jobs = json.loads(engine.snapshot_json())["jobs"]
    assert [j["label"] for j in jobs] == ["10-00 standup"]


def test_state_name_defaults_idle(engine):
    assert engine.state_name() == "idle"
    snap = json.loads(engine.snapshot_json())
    assert snap["state"] == "idle"
    assert snap["jobs"] == []


def test_import_existing_creates_job_and_launches_processor(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "my recording")
    snap = json.loads(engine.snapshot_json())
    assert len(snap["jobs"]) == 1
    assert snap["jobs"][0]["label"] == "my recording"
    # A processing child was launched (in-daemon threads no longer run the SDK).
    launches = engine._test["launcher"].launches
    assert len(launches) == 1
    assert launches[0]["audio"] == a


def test_processing_done_marks_job_done_and_adopts_paths(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    job_id = engine._job_manager.jobs[0].job_id
    # Simulate the child finishing with auto-title-renamed paths.
    renamed = str(tmp_path / "10-00_Retro" / "recording.mp3")
    engine._test["launcher"].launches[0]["on_done"]([renamed, t, n])
    from meeting_recorder.core.job import JobStatus

    job = engine._job_manager.jobs[0]
    assert job.status is JobStatus.DONE
    assert str(job.audio_path) == renamed
    assert job_id not in engine._processors


def test_processing_done_reports_the_finished_job(engine, tmp_path):
    completed = []
    engine._on_job_complete = completed.append
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    renamed = str(tmp_path / "10-00_Retro" / "notes.md")
    engine._test["launcher"].launches[0]["on_done"]([a, t, renamed])

    assert [str(job.notes_path) for job in completed] == [renamed]


def test_failing_completion_listener_still_completes_the_job(engine, tmp_path):
    def boom(_job):
        raise RuntimeError("no notification server")

    engine._on_job_complete = boom
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    engine._test["launcher"].launches[0]["on_done"]([a, t, n])

    assert engine._job_manager.jobs[0].status is JobStatus.DONE


def test_errored_job_is_not_reported_complete(engine, tmp_path):
    completed = []
    engine._on_job_complete = completed.append
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    engine._test["launcher"].launches[0]["on_error"]("boom")

    assert completed == []


def test_cancel_job_kills_running_processor(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    job = engine._job_manager.jobs[0]
    handle = engine._test["launcher"].launches[0]["handle"]
    engine.cancel_job(job.job_id)
    assert handle.cancelled is True
    assert job.job_id not in engine._processors
    assert engine._job_manager.jobs == []


def test_processing_error_marks_job_error(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    engine._test["launcher"].launches[0]["on_error"]("bad key")
    from meeting_recorder.core.job import JobStatus

    job = engine._job_manager.jobs[0]
    assert job.status is JobStatus.ERROR
    assert (job.error_msg or "") == "bad key"


def test_status_text_appears_in_snapshot(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    job_id = json.loads(engine.snapshot_json())["jobs"][0]["job_id"]
    engine._set_job_status_text(job_id, "Transcribing…")
    snap = json.loads(engine.snapshot_json())
    assert snap["jobs"][0]["status_text"] == "Transcribing…"


def test_dismiss_removes_job_and_status_text(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    job_id = json.loads(engine.snapshot_json())["jobs"][0]["job_id"]
    engine._set_job_status_text(job_id, "x")
    engine.dismiss_job(job_id)
    assert json.loads(engine.snapshot_json())["jobs"] == []
    assert job_id not in engine._job_status_text


def test_cancel_job_marks_cancelled_and_removes(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    job = engine._job_manager.jobs[0]
    engine.cancel_job(job.job_id)
    assert job.cancelled is True
    assert engine._job_manager.jobs == []


def test_summarize_duplicate_guard(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    assert engine.summarize_meeting(a, t, n, "m") is None
    # Same audio still processing → rejected.
    assert engine.summarize_meeting(a, t, n, "m") == "This meeting is already being processed."


def test_job_folder_returns_parent(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    job_id = engine._job_manager.jobs[0].job_id
    assert engine.job_folder(job_id) == str(Path(a).parent)
    assert engine.job_folder(9999) is None


def test_start_recording_blocks_without_api_key(engine, monkeypatch):
    monkeypatch.setattr(
        "meeting_recorder.daemon.engine.settings.api_key_error", lambda cfg: "No API key set."
    )
    engine.start_recording("headphones")
    assert engine._test["errors"] == ["No API key set."]
    assert engine._test["ctrl"]["ctrl"].started_with is None


def test_start_recording_starts_with_key(engine):
    engine.set_title("Weekly sync")
    engine.start_recording("speaker")
    assert engine._test["ctrl"]["ctrl"].started_with == ("speaker", "Weekly sync")


def test_title_is_used_by_one_recording_only(engine):
    # A tray start sends no SetTitle, so it must not reuse the previous title.
    ctrl = engine._test["ctrl"]["ctrl"]
    engine.set_title("Standup")
    engine.start_recording("headphones")
    ctrl.state = State.IDLE
    engine.start_recording("headphones")
    assert ctrl.started_with == ("headphones", None)


# ── job cost ──────────────────────────────────────────────────────────────────

_TOTALS = {
    "cost_usd": 0.0412,
    "calls": 3,
    "unknown_cost_calls": 0,
    "input_tokens": 9000,
    "output_tokens": 1500,
    "thinking_tokens": 0,
    "audio_seconds": 0.0,
}


def _job_with_usage(engine, tmp_path, totals=_TOTALS):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    engine._test["launcher"].launches[0]["on_usage"](totals)
    return json.loads(engine.snapshot_json())["jobs"][0]


def test_usage_totals_appear_as_job_cost(engine, tmp_path):
    job = _job_with_usage(engine, tmp_path)
    assert job["cost_text"] == "$0.04 est."


def test_cost_survives_completion_and_error(engine, tmp_path):
    _job_with_usage(engine, tmp_path)
    engine._test["launcher"].launches[0]["on_error"]("summary failed")
    assert json.loads(engine.snapshot_json())["jobs"][0]["cost_text"] == "$0.04 est."


def test_unusable_usage_payload_leaves_no_cost(engine, tmp_path):
    job = _job_with_usage(engine, tmp_path, totals={"calls": "x"})
    assert job["cost_text"] == ""


def test_job_without_usage_has_no_cost(engine, tmp_path):
    a, t, n = _paths(tmp_path)
    engine.import_existing(a, t, n, "r")
    assert json.loads(engine.snapshot_json())["jobs"][0]["cost_text"] == ""


def test_retry_clears_previous_cost(engine, tmp_path):
    job = _job_with_usage(engine, tmp_path)
    engine._test["launcher"].launches[0]["on_error"]("boom")
    engine.retry_job(job["job_id"])
    assert json.loads(engine.snapshot_json())["jobs"][0]["cost_text"] == ""


def test_dismiss_drops_cost(engine, tmp_path):
    job = _job_with_usage(engine, tmp_path)
    engine.dismiss_job(job["job_id"])
    assert job["job_id"] not in engine._job_cost_text


# ── recording status ──────────────────────────────────────────────────────────


class TestStatusText:
    def test_recording_names_the_mode(self):
        assert status_text(State.RECORDING, "speaker", False, "") == "Recording… (speaker mode)"

    def test_paused(self):
        assert status_text(State.PAUSED, "headphones", False, "") == "Paused"

    def test_saving_wins_over_the_last_notice(self):
        assert status_text(State.IDLE, "headphones", True, "x") == "Saving recording…"

    def test_idle_shows_the_last_outcome_or_ready(self):
        assert status_text(State.IDLE, "headphones", False, "") == "Ready to record"
        notice = "Recording discarded."
        assert status_text(State.IDLE, "headphones", False, notice) == notice


def test_snapshot_reports_recording_and_elapsed(engine):
    engine.start_recording("headphones")
    engine._test["ctrl"]["ctrl"].elapsed = 65
    snap = json.loads(engine.snapshot_json())
    assert snap["state"] == "recording"
    assert snap["status"] == "Recording… (headphones mode)"
    assert snap["elapsed"] == 65
    assert snap["countdown"] == 0


def test_timer_refreshes_while_recording_and_stops_when_idle(engine):
    ticker = engine._test["ticker"]
    ctrl = engine._test["ctrl"]["ctrl"]
    engine.start_recording("headphones")
    assert len(ticker.callbacks) == 1

    before = engine._test["changes"]["n"]
    ctrl.elapsed = 1
    ticker.pump()
    assert engine._test["changes"]["n"] == before + 1
    ticker.pump()  # elapsed unchanged (e.g. paused): no redundant snapshot
    assert engine._test["changes"]["n"] == before + 1

    ctrl._set(State.IDLE)
    ticker.pump()
    assert ticker.callbacks == []


def test_saved_recording_reports_paths_and_notice(engine, tmp_path):
    pending = _pending(tmp_path)
    pending.audio_path.write_bytes(b"x")
    engine._test["ctrl"]["ctrl"].finish(pending, Outcome.SAVE)
    assert engine._test["outputs"] == [f"Audio: {pending.audio_path}"]
    assert json.loads(engine.snapshot_json())["status"] == "Recording saved (no transcription)."
    assert engine._job_manager.jobs == []


def test_discarded_recording_sets_notice_until_next_start(engine, tmp_path):
    engine._test["ctrl"]["ctrl"].finish(_pending(tmp_path), Outcome.DISCARD)
    assert json.loads(engine.snapshot_json())["status"] == "Recording discarded."
    engine.start_recording("headphones")
    engine._test["ctrl"]["ctrl"]._set(State.IDLE)
    assert json.loads(engine.snapshot_json())["status"] == "Ready to record"


# ── processing countdown (a job, not a recording state) ──────────────────────


def _stop_with_countdown(engine, tmp_path):
    engine._test["cfg"]["processing_countdown_enabled"] = True
    engine._test["ctrl"]["ctrl"].finish(_pending(tmp_path), Outcome.PROCESS)
    return json.loads(engine.snapshot_json())["jobs"][0]


def test_countdown_job_launches_after_five_seconds(engine, tmp_path):
    job = _stop_with_countdown(engine, tmp_path)
    assert job["status"] == "processing"  # older windows render it with Cancel
    assert job["status_text"] == "Starting transcription in 5s…"
    launcher, ticker = engine._test["launcher"], engine._test["ticker"]

    for remaining in (4, 3, 2, 1):
        ticker.pump()
        assert json.loads(engine.snapshot_json())["jobs"][0]["status_text"] == (
            f"Starting transcription in {remaining}s…"
        )
    assert launcher.launches == []

    ticker.pump()
    assert len(launcher.launches) == 1
    assert ticker.callbacks == []


def test_cancelling_the_countdown_job_never_launches(engine, tmp_path):
    job = _stop_with_countdown(engine, tmp_path)
    engine.cancel_job(job["job_id"])
    for _ in range(6):
        engine._test["ticker"].pump()
    assert engine._test["launcher"].launches == []
    assert engine._job_manager.jobs == []


def test_cancel_countdown_method_cancels_the_newest_countdown(engine, tmp_path):
    # D-Bus CancelCountdown, still called by windows from older versions.
    _stop_with_countdown(engine, tmp_path)
    engine._test["ctrl"]["ctrl"].finish(_pending(tmp_path, "second"), Outcome.PROCESS)
    engine.cancel_countdown()
    assert [j.label for j in engine._job_manager.jobs] == ["10-00 standup"]


def test_recording_can_start_during_a_countdown(engine, tmp_path):
    _stop_with_countdown(engine, tmp_path)
    engine.start_recording("headphones")
    assert engine.state_name() == "recording"


# ── quitting ─────────────────────────────────────────────────────────────────


def test_quit_when_idle_is_ready_at_once(engine):
    ready = []
    engine.prepare_quit(lambda: ready.append(True))
    assert ready == [True]


def test_quit_waits_until_the_recording_is_saved(engine, tmp_path):
    engine.start_recording("headphones")
    ready = []
    engine.prepare_quit(lambda: ready.append(True))
    ctrl = engine._test["ctrl"]["ctrl"]
    assert "cancel_and_save" in ctrl.calls
    assert ready == []

    ctrl.finish(_pending(tmp_path), Outcome.SAVE)
    assert ready == [True]


def test_recording_finishing_during_quit_is_queued_not_launched(engine, tmp_path):
    ctrl = engine._test["ctrl"]["ctrl"]
    ctrl.saving = True  # an earlier Stop is still joining segments
    ready = []
    engine.prepare_quit(lambda: ready.append(True))
    assert ready == []

    ctrl.finish(_pending(tmp_path), Outcome.PROCESS)
    assert ready == [True]
    assert engine._test["launcher"].launches == []
    assert engine._job_manager.jobs[0].status is JobStatus.PROCESSING  # restored as Retry
