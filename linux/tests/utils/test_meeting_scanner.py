"""Tests for how the Library scan picks up per-meeting AI usage."""

import json

import pytest

from meeting_recorder.processing.usage import USAGE_FILE, append_usage, new_record
from meeting_recorder.utils.meeting_scanner import scan_meetings


def _meeting(root, name="2026-12-14_23-19"):
    meeting_dir = root / name
    meeting_dir.mkdir(parents=True)
    # A stored duration skips the ffprobe call.
    (meeting_dir / "meeting.json").write_text(json.dumps({"duration_seconds": 105}))
    return meeting_dir


def test_old_meeting_without_usage_has_no_totals(tmp_path):
    _meeting(tmp_path)
    [meeting] = scan_meetings(str(tmp_path))
    assert meeting.usage_totals is None


@pytest.mark.parametrize("content", ["", "{not json", '{"calls": "oops"}', "[1, 2]"])
def test_unusable_usage_file_never_breaks_the_scan(tmp_path, content):
    (_meeting(tmp_path) / USAGE_FILE).write_text(content)
    [meeting] = scan_meetings(str(tmp_path))
    assert meeting.usage_totals is None


def test_recorded_usage_is_totalled(tmp_path):
    meeting_dir = _meeting(tmp_path)
    append_usage(
        meeting_dir,
        new_record("transcription", "elevenlabs", "scribe_v3", audio_seconds=1800.0),
    )
    append_usage(
        meeting_dir,
        new_record("summarization", "gemini", "gemini-4-carbon", input_tokens=10_000),
    )

    [meeting] = scan_meetings(str(tmp_path))

    assert meeting.usage_totals is not None
    assert meeting.usage_totals.calls == 2
    assert meeting.usage_totals.cost_usd == pytest.approx(0.10 + 10_000 * 4.00 / 1_000_000)
