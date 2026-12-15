"""Tests for Pipeline cancellation and input validation (no network)."""

from pathlib import Path

import pytest

from meeting_recorder.core.task_runner import CancelToken
from meeting_recorder.processing.pipeline import Pipeline, PipelineCancelled


def _pipeline(audio: Path | None) -> Pipeline:
    return Pipeline(
        config={"transcription_service": "gemini", "summarization_service": "gemini"},
        audio_path=audio,
        transcript_path=None,
        notes_path=None,
    )


class TestPipelineGuards:
    def test_missing_audio_path_fails_fast(self):
        with pytest.raises(ValueError, match="audio path"):
            _pipeline(None).run()

    def test_cancelled_token_stops_before_any_provider_work(self, tmp_path):
        token = CancelToken()
        token.cancel()
        # Raises PipelineCancelled before any provider is created, so no
        # network/API key is needed for this test.
        with pytest.raises(PipelineCancelled):
            _pipeline(tmp_path / "recording.mp3").run(cancel_token=token)

    def test_uncancelled_token_proceeds_to_provider_creation(self, tmp_path):
        # With gemini selected and no API key, provider creation/transcription
        # is the next step after the cancel check — reaching an error that is
        # NOT PipelineCancelled proves the token check passed.
        token = CancelToken()
        with pytest.raises(Exception) as excinfo:
            _pipeline(tmp_path / "recording.mp3").run(cancel_token=token)
        assert not isinstance(excinfo.value, PipelineCancelled)


# ── usage recording ───────────────────────────────────────────────────────────


from meeting_recorder.processing import summarization, transcription  # noqa: E402
from meeting_recorder.processing.usage import new_record, read_usage  # noqa: E402


class _FakeTranscriber:
    def __init__(self, on_usage):
        self._on_usage = on_usage

    def transcribe(self, audio_path, on_status=None):
        self._on_usage(new_record("transcription", "gemini", "gemini-3.8-flash", input_tokens=10))
        return "[00:00:01] **Ann:** Hello."


class _FakeSummarizer:
    def __init__(self, on_usage, fail=False):
        self._on_usage = on_usage
        self._fail = fail

    def summarize(self, transcript, on_status=None):
        if self._fail:
            raise RuntimeError("summary failed")
        self._on_usage(new_record("summarization", "gemini", "gemini-3.8-flash", input_tokens=5))
        return "Weekly Sync"


@pytest.fixture
def fake_providers(monkeypatch):
    state = {"fail_summary": False}
    monkeypatch.setattr(
        transcription,
        "create_transcription_provider",
        lambda config, on_usage=None: _FakeTranscriber(on_usage),
    )
    monkeypatch.setattr(
        summarization,
        "create_summarization_provider",
        lambda config, on_usage=None: _FakeSummarizer(on_usage, state["fail_summary"]),
    )
    return state


def _meeting_pipeline(meeting_dir: Path, auto_title: bool) -> Pipeline:
    meeting_dir.mkdir(parents=True)
    audio = meeting_dir / "recording.mp3"
    audio.write_bytes(b"AUDIO")
    return Pipeline(
        config={"auto_title": auto_title},
        audio_path=audio,
        transcript_path=meeting_dir / "transcript.md",
        notes_path=meeting_dir / "notes.md",
    )


class TestPipelineUsage:
    def test_records_each_stage_in_the_meeting_folder(self, tmp_path, fake_providers):
        pipeline = _meeting_pipeline(tmp_path / "2026-12-14_23-19", auto_title=False)

        pipeline.run()

        stages = [r.stage for r in read_usage(tmp_path / "2026-12-14_23-19")]
        assert stages == ["transcription", "summarization"]
        assert [r.stage for r in pipeline.usage_records] == stages

    def test_auto_title_usage_moves_with_the_renamed_folder(self, tmp_path, fake_providers):
        pipeline = _meeting_pipeline(tmp_path / "2026-12-14_23-19", auto_title=True)

        pipeline.run()

        _, transcript_path, _ = pipeline.output_paths
        assert transcript_path.parent != tmp_path / "2026-12-14_23-19"  # renamed
        stages = [r.stage for r in read_usage(transcript_path.parent)]
        assert stages == ["transcription", "summarization", "title"]

    def test_failed_summary_keeps_transcription_usage(self, tmp_path, fake_providers):
        fake_providers["fail_summary"] = True
        meeting_dir = tmp_path / "2026-12-14_23-19"
        pipeline = _meeting_pipeline(meeting_dir, auto_title=False)

        with pytest.raises(RuntimeError, match="summary failed"):
            pipeline.run()

        assert [r.stage for r in read_usage(meeting_dir)] == ["transcription"]
        assert [r.stage for r in pipeline.usage_records] == ["transcription"]


# ── speaker-name pass ─────────────────────────────────────────────────────────


class _NumberingTranscriber(_FakeTranscriber):
    needs_speaker_names = True

    def transcribe(self, audio_path, on_status=None):
        self._on_usage(new_record("transcription", "soniox", "stt-async-v6", audio_seconds=60.0))
        return "[00:00:01] **Person 1:** Hi, I'm Dana.\n[00:00:04] **Person 2:** Hello."


class _RecordingSummarizer:
    """Answers the naming prompt with a mapping and notes what it was asked."""

    def __init__(self, config, on_usage, state):
        self._config = config
        self._on_usage = on_usage
        self._state = state

    def summarize(self, transcript, on_status=None):
        self._state["seen"].append((self._config.get("summarization_prompt"), transcript))
        self._on_usage(new_record("summarization", "gemini", "gemini-3.8-flash", input_tokens=5))
        prompt = self._config.get("summarization_prompt") or ""
        if "labels its speakers" in prompt:
            if self._state["naming_fails"]:
                raise RuntimeError("naming failed")
            return '{"Person 1": "Dana", "Person 2": null}'
        return "Notes"


@pytest.fixture
def naming_providers(monkeypatch):
    state = {"seen": [], "naming_fails": False, "numbering": True}
    monkeypatch.setattr(
        transcription,
        "create_transcription_provider",
        lambda config, on_usage=None: (
            _NumberingTranscriber(on_usage) if state["numbering"] else _FakeTranscriber(on_usage)
        ),
    )
    monkeypatch.setattr(
        summarization,
        "create_summarization_provider",
        lambda config, on_usage=None: _RecordingSummarizer(config, on_usage, state),
    )
    return state


class TestSpeakerNamePass:
    def test_names_are_applied_before_notes_and_recorded(self, tmp_path, naming_providers):
        meeting_dir = tmp_path / "2026-12-15_09-00"
        _meeting_pipeline(meeting_dir, auto_title=False).run()

        transcript = (meeting_dir / "transcript.md").read_text()
        assert transcript.splitlines() == [
            "[00:00:01] **Dana:** Hi, I'm Dana.",
            "[00:00:04] **Person 2:** Hello.",
        ]
        # The notes were written from the named transcript.
        assert naming_providers["seen"][-1][1] == transcript
        assert [r.stage for r in read_usage(meeting_dir)] == [
            "transcription",
            "speaker_names",
            "summarization",
        ]

    def test_failed_naming_keeps_person_labels(self, tmp_path, naming_providers):
        naming_providers["naming_fails"] = True
        meeting_dir = tmp_path / "2026-12-15_09-00"
        _meeting_pipeline(meeting_dir, auto_title=False).run()

        assert "**Person 1:** Hi, I'm Dana." in (meeting_dir / "transcript.md").read_text()

    def test_skipped_for_services_that_name_speakers(self, tmp_path, naming_providers):
        naming_providers["numbering"] = False
        meeting_dir = tmp_path / "2026-12-15_09-00"
        _meeting_pipeline(meeting_dir, auto_title=False).run()

        prompts = [prompt for prompt, _ in naming_providers["seen"]]
        assert not any("labels its speakers" in (p or "") for p in prompts)
        assert "speaker_names" not in [r.stage for r in read_usage(meeting_dir)]
