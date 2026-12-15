"""Tests for the shared title helpers and the ``--process --title`` child."""

import json
from pathlib import Path

import pytest

from meeting_recorder.daemon import processor
from meeting_recorder.processing import summarization
from meeting_recorder.processing.title import (
    apply_title,
    clean_title,
    generate_title,
    summarization_key_error,
)
from meeting_recorder.processing.usage import new_record, read_usage
from meeting_recorder.utils.meeting_scanner import read_metadata


class _FakeTitler:
    def __init__(self, config, on_usage, answer):
        self.prompt = config.get("summarization_prompt")
        self._on_usage = on_usage
        self._answer = answer

    def summarize(self, notes, on_status=None):
        if self._on_usage:
            self._on_usage(
                new_record("summarization", "gemini", "gemini-3.8-flash", input_tokens=3)
            )
        return self._answer


@pytest.fixture
def titler(monkeypatch):
    state = {"answer": ' "Weekly Sync" ', "made": []}

    def make(config, on_usage=None):
        provider = _FakeTitler(config, on_usage, state["answer"])
        state["made"].append(provider)
        return provider

    monkeypatch.setattr(summarization, "create_summarization_provider", make)
    return state


class TestHelpers:
    def test_clean_title_strips_quotes_and_space(self):
        assert clean_title('  "Budget review"\n') == "Budget review"
        assert clean_title("'Standup'") == "Standup"

    def test_key_error_only_for_gemini_summarization(self):
        assert summarization_key_error({}) is not None
        assert summarization_key_error({"gemini_api_key": "AIza"}) is None
        assert summarization_key_error({"summarization_service": "ollama"}) is None

    def test_missing_transcription_key_does_not_block_title(self):
        cfg = {"transcription_service": "elevenlabs", "summarization_service": "ollama"}
        assert summarization_key_error(cfg) is None

    def test_generate_title_uses_title_prompt(self, titler):
        assert generate_title({"title_prompt": "TITLE IT"}, "notes") == "Weekly Sync"
        assert titler["made"][0].prompt == "TITLE IT"

    def test_generate_title_defaults_to_built_in_prompt(self, titler):
        generate_title({"title_prompt": ""}, "notes")
        assert titler["made"][0].prompt

    def test_apply_title_writes_metadata_and_renames(self, tmp_path):
        meeting = tmp_path / "2026-12-14_23-19"
        meeting.mkdir()
        new_path = apply_title(meeting, "Weekly Sync")
        assert not meeting.exists()
        assert new_path.name.startswith("2026-12-14_23-19_")
        assert read_metadata(new_path)["title"] == "Weekly Sync"


@pytest.fixture
def child(monkeypatch, titler):
    cfg = {"gemini_api_key": "AIza-test"}
    monkeypatch.setattr("meeting_recorder.config.settings.load", lambda: dict(cfg))
    monkeypatch.setattr("meeting_recorder.utils.logging_setup.setup_logging", lambda role: None)
    return cfg


def _run_title(capsys, meeting_dir):
    argv = ["meeting-recorder", "--process", "--title", str(meeting_dir)]
    code = processor.run_processor_child(argv)
    return code, capsys.readouterr().out.splitlines()[-1]


def _meeting(tmp_path, notes=True):
    meeting = tmp_path / "2026-12-14_23-19"
    meeting.mkdir()
    if notes:
        (meeting / "notes.md").write_text("We planned the week.", encoding="utf-8")
    return meeting


class TestTitleChild:
    def test_titles_renames_and_records_usage(self, child, capsys, tmp_path):
        code, line = _run_title(capsys, _meeting(tmp_path))
        assert code == 0
        result = json.loads(line[len("RESULT:") :])
        assert result["title"] == "Weekly Sync"
        assert [r.stage for r in read_usage(Path(result["path"]))] == ["title"]

    def test_missing_notes_is_an_error(self, child, capsys, tmp_path):
        code, line = _run_title(capsys, _meeting(tmp_path, notes=False))
        assert code == 1
        assert line == "ERROR:notes.md not found"

    def test_missing_key_is_an_error(self, child, capsys, tmp_path):
        child.clear()
        code, line = _run_title(capsys, _meeting(tmp_path))
        assert code == 1
        assert "API key" in line

    def test_empty_answer_is_an_error(self, child, capsys, tmp_path, titler):
        titler["answer"] = '  ""  '
        meeting = _meeting(tmp_path)
        code, line = _run_title(capsys, meeting)
        assert code == 1
        assert meeting.exists()  # not renamed
