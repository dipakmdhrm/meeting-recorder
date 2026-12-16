"""
Tests for startup recovery of recordings the daemon never finished.

Meeting folders are real temp dirs; ffmpeg is a fake ``run`` that writes the
joined output (or fails), so no ffmpeg is needed.
"""

import subprocess
from pathlib import Path

from meeting_recorder.audio.recorder import LOCK_NAME
from meeting_recorder.audio.recovery import recover_folder, recover_interrupted

LATER = 2**40  # a "daemon started at" time after every lock in these tests


class FakeRun:
    def __init__(self, returncode=0):
        self.returncode = returncode
        self.calls = []

    def __call__(self, argv, **_kw):
        self.calls.append(argv)
        if self.returncode == 0:
            Path(argv[-1]).write_bytes(b"joined")
        return subprocess.CompletedProcess(argv, self.returncode, b"", b"bad data")


def _folder(root: Path, name="2026-03-01_14-30", segments=(b"a",), lock=True, audio=None):
    folder = root / name
    folder.mkdir(parents=True)
    for i, data in enumerate(segments):
        (folder / f"recording_seg{i:03d}.mp3").write_bytes(data)
    if audio is not None:
        (folder / "recording.mp3").write_bytes(audio)
    if lock:
        (folder / LOCK_NAME).touch()
    return folder


def test_single_segment_becomes_the_recording(tmp_path):
    folder = _folder(tmp_path)
    assert recover_interrupted(str(tmp_path), LATER, run=FakeRun()) == [folder]
    assert (folder / "recording.mp3").read_bytes() == b"a"
    assert sorted(p.name for p in folder.iterdir()) == ["recording.mp3"]


def test_several_segments_are_joined(tmp_path):
    folder = _folder(tmp_path, segments=(b"a", b"b", b""))
    run = FakeRun()
    recover_interrupted(str(tmp_path), LATER, run=run)
    assert len(run.calls) == 1
    assert sorted(p.name for p in folder.iterdir()) == ["recording.mp3"]


def test_failed_join_keeps_segments_but_unhides_the_folder(tmp_path):
    folder = _folder(tmp_path, segments=(b"a", b"b"))
    assert recover_folder(folder, run=FakeRun(returncode=1))
    names = sorted(p.name for p in folder.iterdir())
    assert names == ["recording_seg000.mp3", "recording_seg001.mp3"]


def test_crash_after_join_just_removes_the_lock(tmp_path):
    folder = _folder(tmp_path, segments=(), audio=b"done")
    run = FakeRun()
    assert recover_folder(folder, run=run)
    assert run.calls == []
    assert not (folder / LOCK_NAME).exists()
    assert (folder / "recording.mp3").read_bytes() == b"done"


def test_folders_without_a_lock_are_left_alone(tmp_path):
    folder = _folder(tmp_path, segments=(b"a", b"b"), lock=False)
    run = FakeRun()
    assert recover_interrupted(str(tmp_path), LATER, run=run) == []
    assert run.calls == []
    assert (folder / "recording_seg001.mp3").exists()


def test_android_recording_in_progress_is_left_alone(tmp_path):
    # A synced Android folder: lock plus recording.m4a, no Linux segments.
    folder = _folder(tmp_path, segments=())
    (folder / "recording.m4a").write_bytes(b"x")
    assert recover_interrupted(str(tmp_path), LATER, run=FakeRun()) == []
    assert (folder / LOCK_NAME).exists()


def test_recording_started_after_the_daemon_is_skipped(tmp_path):
    folder = _folder(tmp_path)
    assert recover_interrupted(str(tmp_path), started_before=0, run=FakeRun()) == []
    assert (folder / LOCK_NAME).exists()


def test_missing_output_folder_recovers_nothing(tmp_path):
    assert recover_interrupted(str(tmp_path / "nope"), LATER, run=FakeRun()) == []
