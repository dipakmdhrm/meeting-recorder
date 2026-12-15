"""Tests for the AssemblyAI transcription provider (no network)."""

from __future__ import annotations

import json

import pytest

from meeting_recorder.processing.providers.assemblyai import (
    AssemblyAIProvider,
    format_assemblyai_transcript,
    transcript_request,
)
from meeting_recorder.processing.transcription import create_transcription_provider

from ._fake_api import FakeApi, http_error

_DONE = {
    "id": "t1",
    "status": "completed",
    "audio_duration": 1800,
    "utterances": [
        {"speaker": "A", "start": 1200, "text": "Hi, I'm Dana."},
        {"speaker": "B", "start": 4000, "text": "Hello Dana."},
    ],
}


def _routes(overrides=None):
    routes = {
        ("POST", "/upload"): {"upload_url": "https://cdn/upload/1"},
        ("POST", "/transcript"): {"id": "t1", "status": "queued"},
        ("GET", "/transcript/t1"): [{"status": "processing"}, _DONE],
        ("DELETE", "/transcript/t1"): {"id": "t1"},
    }
    routes.update(overrides or {})
    return routes


def _provider(api, **kwargs):
    clock = iter(float(i) for i in range(1000))
    return AssemblyAIProvider(
        api_key="aai-key",
        http_open=api,
        retry_sleep_fn=lambda _s: None,
        sleep_fn=lambda _s: None,
        monotonic_fn=lambda: next(clock),
        **kwargs,
    )


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "recording.mp3"
    path.write_bytes(b"AUDIO")
    return path


class TestPureHelpers:
    def test_stt_3_7_falls_back_to_universal_2(self):
        body = transcript_request("https://cdn/u", "assemblyai-stt-3-7")
        assert body == {
            "audio_url": "https://cdn/u",
            "speech_models": ["assemblyai-stt-3-7", "universal-2"],
            "speaker_labels": True,
            "language_detection": True,
        }

    def test_universal_2_alone(self):
        assert transcript_request("u", "universal-2")["speech_models"] == ["universal-2"]

    def test_formats_utterances_as_person_turns(self):
        assert format_assemblyai_transcript(_DONE).splitlines() == [
            "[00:00:01] **Person 1:** Hi, I'm Dana.",
            "[00:00:04] **Person 2:** Hello Dana.",
        ]

    def test_falls_back_to_text(self):
        assert format_assemblyai_transcript({"text": " plain "}) == "plain"


class TestTranscribe:
    def test_full_flow_and_cleanup(self, audio):
        api = FakeApi(_routes())

        result = _provider(api, model="universal-2").transcribe(audio)

        assert result.startswith("[00:00:01] **Person 1:** Hi, I'm Dana.")
        assert api.methods_and_paths() == [
            ("POST", "/upload"),
            ("POST", "/transcript"),
            ("GET", "/transcript/t1"),
            ("GET", "/transcript/t1"),
            ("DELETE", "/transcript/t1"),
        ]
        upload = api.calls[0][2]
        assert upload.get_header("Authorization") == "aai-key"
        assert upload.get_header("Content-type") == "application/octet-stream"
        assert upload.data == b"AUDIO"
        create = api.calls[1][2]
        assert json.loads(create.data)["speech_models"] == ["universal-2"]
        assert json.loads(create.data)["audio_url"] == "https://cdn/upload/1"

    def test_job_error_raises_and_still_deletes(self, audio):
        api = FakeApi(
            _routes({("GET", "/transcript/t1"): {"status": "error", "error": "Bad audio"}})
        )

        with pytest.raises(RuntimeError, match="AssemblyAI error: Bad audio"):
            _provider(api).transcribe(audio)
        assert api.methods_and_paths()[-1] == ("DELETE", "/transcript/t1")

    def test_timeout_raises_and_still_deletes(self, audio):
        api = FakeApi(_routes({("GET", "/transcript/t1"): {"status": "processing"}}))

        with pytest.raises(RuntimeError, match="did not finish transcribing"):
            _provider(api, timeout_minutes=1).transcribe(audio)
        assert api.methods_and_paths()[-1] == ("DELETE", "/transcript/t1")

    def test_failed_cleanup_does_not_hide_the_transcript(self, audio):
        api = FakeApi(_routes({("DELETE", "/transcript/t1"): http_error(500, {})}))

        assert "Dana" in _provider(api).transcribe(audio)

    def test_bad_key_fails_with_api_message(self, audio):
        api = FakeApi({("POST", "/upload"): http_error(401, {"error": "Invalid API key"})})

        with pytest.raises(RuntimeError, match="AssemblyAI error: Invalid API key"):
            _provider(api).transcribe(audio)

    def test_reports_usage_from_audio_duration(self, audio):
        seen = []

        _provider(FakeApi(_routes()), on_usage=seen.append).transcribe(audio)

        [record] = seen
        assert (record.stage, record.service, record.model) == (
            "transcription",
            "assemblyai",
            "assemblyai-stt-3-7",
        )
        assert record.audio_seconds == 1800
        assert record.cost_usd == pytest.approx(0.115)

    def test_wants_speaker_names(self):
        assert AssemblyAIProvider.needs_speaker_names is True


def test_factory_builds_assemblyai_provider():
    provider = create_transcription_provider(
        {
            "transcription_service": "assemblyai",
            "assemblyai_api_key": "aai-key",
            "assemblyai_model": "universal-2",
        }
    )
    assert isinstance(provider, AssemblyAIProvider)
    assert provider._model == "universal-2"
