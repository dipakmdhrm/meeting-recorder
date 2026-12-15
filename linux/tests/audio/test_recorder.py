"""
Tests for the segment-based Recorder: segments, the lock file, joining,
discarding and failure reporting.

ffmpeg is replaced by a fake spawner whose processes "exit" when the test says
so (writing their output file first, like ffmpeg finalizing a segment), and
time by a fake clock, so no ffmpeg, audio server or main loop is needed.
"""

from pathlib import Path

import pytest

from meeting_recorder.audio.mixer import concat_list_text
from meeting_recorder.audio.recorder import (
    LOCK_NAME,
    Recorder,
    RecordingError,
    segment_files,
)


class FakeProcess:
    def __init__(self, argv, on_exit):
        self.argv = argv
        self.on_exit = on_exit
        self.terminated = False
        self.exited = False

    @property
    def output(self) -> Path:
        return Path(self.argv[-1])

    def terminate(self):
        self.terminated = True

    def exit(self, returncode=0, stderr=None, write=b"audio"):
        if write is not None:
            self.output.write_bytes(write)
        self.exited = True
        self.on_exit(returncode, stderr or [])


class FakeSpawn:
    def __init__(self, missing=False):
        self.procs: list[FakeProcess] = []
        self.missing = missing

    def __call__(self, argv, on_exit):
        if self.missing:
            raise OSError("No such file or directory")
        proc = FakeProcess(argv, on_exit)
        self.procs.append(proc)
        return proc

    @property
    def segments(self):
        return [p for p in self.procs if "concat" not in p.argv]

    @property
    def concat(self):
        return [p for p in self.procs if "concat" in p.argv]


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Harness:
    def __init__(self, tmp_path, mode="headphones", missing=False):
        self.out = tmp_path / "2026-03-01_14-30" / "recording.mp3"
        self.spawn = FakeSpawn(missing=missing)
        self.clock = Clock()
        self.errors: list[str] = []
        self.done: list[tuple[Path | None, str | None]] = []
        self.recorder = Recorder(
            self.out,
            mode=mode,
            on_error=self.errors.append,
            spawn=self.spawn,
            clock=self.clock,
            devices=lambda m: ("mic", None if m == "speaker" else "sink.monitor"),
        )

    @property
    def lock(self) -> Path:
        return self.out.parent / LOCK_NAME

    def stop(self, keep=True):
        self.recorder.stop(lambda a, e: self.done.append((a, e)), keep=keep)

    def exit_terminated(self):
        for proc in self.spawn.segments:
            if proc.terminated and not proc.exited:
                proc.exit(returncode=255)


class TestStart:
    def test_records_mic_and_monitor_into_the_first_segment(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        argv = h.spawn.segments[0].argv
        assert "mic" in argv and "sink.monitor" in argv
        assert argv[-1].endswith("recording_seg000.mp3")

    def test_speaker_mode_records_only_the_mic(self, tmp_path):
        h = Harness(tmp_path, mode="speaker")
        h.recorder.start()
        assert "sink.monitor" not in h.spawn.segments[0].argv

    def test_lock_file_marks_the_folder_while_recording(self, tmp_path):
        # The Library skips folders with this lock instead of showing (and
        # caching the duration of) a half-written segment.
        h = Harness(tmp_path)
        h.recorder.start()
        assert h.lock.exists()

    def test_missing_ffmpeg_raises_and_leaves_no_lock(self, tmp_path):
        h = Harness(tmp_path, missing=True)
        with pytest.raises(RecordingError, match="ffmpeg"):
            h.recorder.start()
        assert not h.lock.exists()

    def test_device_errors_propagate(self, tmp_path):
        def no_mic(_mode):
            raise RecordingError("No microphone found. Check audio setup.")

        h = Harness(tmp_path)
        h.recorder._devices = no_mic
        with pytest.raises(RecordingError, match="microphone"):
            h.recorder.start()
        assert h.spawn.procs == []


class TestStopAndJoin:
    def test_single_segment_becomes_the_recording(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.stop()
        assert h.spawn.segments[0].terminated
        assert h.done == []  # ffmpeg still finalizing the file

        h.exit_terminated()
        assert h.done == [(h.out, None)]
        assert h.out.read_bytes() == b"audio"
        assert segment_files(h.out) == []
        assert not h.lock.exists()

    def test_paused_recording_joins_its_segments(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.recorder.pause()
        h.exit_terminated()
        h.recorder.resume()
        assert h.spawn.segments[1].argv[-1].endswith("recording_seg001.mp3")
        h.stop()
        h.exit_terminated()

        assert len(h.spawn.concat) == 1
        assert h.done == []
        h.spawn.concat[0].exit()
        assert h.done == [(h.out, None)]
        assert segment_files(h.out) == []
        assert not (h.out.parent / "recording_concat.txt").exists()
        assert not h.lock.exists()

    def test_join_waits_for_a_segment_still_finalizing(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.recorder.pause()
        h.recorder.resume()  # first ffmpeg hasn't exited yet
        h.stop()
        h.spawn.segments[1].exit(returncode=255)
        assert h.spawn.concat == []
        h.spawn.segments[0].exit(returncode=255)
        assert len(h.spawn.concat) == 1

    def test_failed_join_is_reported_and_keeps_the_segments(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.recorder.pause()
        h.exit_terminated()
        h.recorder.resume()
        h.stop()
        h.exit_terminated()
        h.spawn.concat[0].exit(returncode=1, stderr=["Invalid data"], write=None)

        audio, error = h.done[0]
        assert audio is None
        assert "Invalid data" in error and str(h.out.parent) in error
        assert len(segment_files(h.out)) == 2
        assert not h.lock.exists()  # the Library shows the folder again

    def test_nothing_recorded_is_an_error(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.stop()
        h.spawn.segments[0].exit(returncode=255, write=b"")
        assert h.done == [(None, "No audio was recorded.")]
        assert segment_files(h.out) == []

    def test_discard_deletes_everything(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.stop(keep=False)
        h.exit_terminated()
        assert h.done == [(None, None)]
        assert not h.out.parent.exists()

    def test_second_stop_is_ignored(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.stop()
        h.stop()
        h.exit_terminated()
        assert len(h.done) == 1


class TestFailure:
    def test_ffmpeg_dying_is_reported_once_with_its_stderr(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.spawn.segments[0].exit(returncode=1, stderr=["Connection refused"])
        assert len(h.errors) == 1
        assert "code 1" in h.errors[0] and "Connection refused" in h.errors[0]

    def test_audio_from_a_dead_ffmpeg_is_still_saved(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.spawn.segments[0].exit(returncode=1)
        h.stop()
        assert h.done == [(h.out, None)]

    def test_intentional_exits_are_not_failures(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.recorder.pause()
        h.exit_terminated()
        h.recorder.resume()
        h.stop()
        h.exit_terminated()
        assert h.errors == []


class TestElapsed:
    def test_paused_time_is_not_counted(self, tmp_path):
        h = Harness(tmp_path)
        h.recorder.start()
        h.clock.now += 10
        assert h.recorder.elapsed == 10
        h.recorder.pause()
        h.clock.now += 60
        assert h.recorder.elapsed == 10
        h.recorder.resume()
        h.clock.now += 5
        assert h.recorder.elapsed == 15


class TestConcatList:
    def test_quotes_in_paths_are_escaped(self, tmp_path):
        # Titles keep apostrophes ("Team's sync"); an unescaped quote broke the join.
        seg = tmp_path / "2026-03-01_14-30_Team's_sync" / "recording_seg000.mp3"
        text = concat_list_text([seg])
        assert text.startswith("file '") and text.endswith("recording_seg000.mp3'\n")
        assert "Team'\\''s_sync" in text
