"""Tests for the shared speaker-turn formatter."""

from meeting_recorder.processing.providers.diarized import Turn, format_turns, timestamp


def test_timestamp():
    assert timestamp(0) == "00:00:00"
    assert timestamp(3725.9) == "01:02:05"


def test_merges_consecutive_turns_of_one_speaker():
    turns = [Turn(1.0, "A", "Hi."), Turn(2.0, "A", "Again."), Turn(4.0, "B", "Hello.")]
    assert format_turns(turns).splitlines() == [
        "[00:00:01] **Person 1:** Hi. Again.",
        "[00:00:04] **Person 2:** Hello.",
    ]


def test_provider_names_win_and_unnamed_are_numbered_in_order():
    turns = [Turn(0, "2", "a"), Turn(1, "1", "b"), Turn(2, "3", "c")]
    assert format_turns(turns, {"1": "Dana"}).splitlines() == [
        "[00:00:00] **Person 1:** a",
        "[00:00:01] **Dana:** b",
        "[00:00:02] **Person 2:** c",
    ]


def test_speakerless_turns_join_current_or_are_unknown():
    assert format_turns([Turn(0, None, "[music]"), Turn(1, "A", "Hi.")]).splitlines() == [
        "[00:00:00] **Unknown:** [music]",
        "[00:00:01] **Person 1:** Hi.",
    ]
    assert format_turns([Turn(0, "A", "Hi."), Turn(1, None, "[laughs]")]) == (
        "[00:00:00] **Person 1:** Hi. [laughs]"
    )


def test_empty_text_is_skipped_and_no_turns_is_empty():
    assert format_turns([Turn(0, "A", "  ")]) == ""
    assert format_turns([]) == ""
