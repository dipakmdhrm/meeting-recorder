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
