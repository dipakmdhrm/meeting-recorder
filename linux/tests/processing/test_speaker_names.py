"""Tests for the pure speaker-name pass helpers."""

import json

import pytest

from meeting_recorder.processing.speaker_names import (
    SPEAKER_NAMES_PROMPT,
    apply_names,
    parse_name_mapping,
    person_labels,
)

TRANSCRIPT = (
    "[00:00:01] **Person 1:** Hi, I'm Dana.\n"
    "[00:00:04] **Person 2:** Hello Dana, Person 1 said hi.\n"
    "[00:00:07] **Person 1:** Yes.\n"
    "[00:00:09] **Person 3:** Hmm."
)
LABELS = ["Person 1", "Person 2", "Person 3"]


def test_person_labels_in_order():
    assert person_labels(TRANSCRIPT) == LABELS
    assert person_labels("[00:00:01] **Dana:** Hi.") == []


def test_prompt_formats_with_transcript_and_keeps_json_example():
    prompt = SPEAKER_NAMES_PROMPT.format(transcript=TRANSCRIPT)
    assert TRANSCRIPT in prompt
    assert '{"Person 1": "Alice", "Person 2": null}' in prompt


class TestParseNameMapping:
    def test_plain_json(self):
        reply = '{"Person 1": "Dana", "Person 2": "Sam", "Person 3": null}'
        assert parse_name_mapping(reply, LABELS) == {"Person 1": "Dana", "Person 2": "Sam"}

    def test_fenced_json_with_prose(self):
        reply = 'Here you go:\n```json\n{"Person 1": "Dana"}\n```\nHope this helps.'
        assert parse_name_mapping(reply, LABELS) == {"Person 1": "Dana"}

    def test_unknown_labels_and_bad_values_are_ignored(self):
        reply = '{"Person 1": "  Dana   Lee ", "Person 2": "", "Person 3": 7, "Person 9": "Ghost"}'
        assert parse_name_mapping(reply, LABELS) == {"Person 1": "Dana Lee"}

    @pytest.mark.parametrize("name", ["Person 2", "speaker 1", "x" * 61, "**Dana**"])
    def test_unusable_names_are_dropped(self, name):
        reply = json.dumps({"Person 1": name})
        assert parse_name_mapping(reply, LABELS) == {}

    def test_name_given_to_two_speakers_is_dropped(self):
        reply = '{"Person 1": "Dana", "Person 2": "dana", "Person 3": "Sam"}'
        assert parse_name_mapping(reply, LABELS) == {"Person 3": "Sam"}

    @pytest.mark.parametrize("reply", ["", "no json here", "{not json}", "[1, 2]", '"Dana"'])
    def test_garbage_gives_no_names(self, reply):
        assert parse_name_mapping(reply, LABELS) == {}


def test_apply_names_only_touches_speaker_markers():
    named = apply_names(TRANSCRIPT, {"Person 1": "Dana", "Person 2": "Sam"})
    assert named.splitlines() == [
        "[00:00:01] **Dana:** Hi, I'm Dana.",
        "[00:00:04] **Sam:** Hello Dana, Person 1 said hi.",
        "[00:00:07] **Dana:** Yes.",
        "[00:00:09] **Person 3:** Hmm.",
    ]


def test_apply_empty_mapping_is_unchanged():
    assert apply_names(TRANSCRIPT, {}) == TRANSCRIPT
