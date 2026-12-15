"""Tests for the Soniox transcription provider (no network)."""

from __future__ import annotations

import json

import pytest

from meeting_recorder.processing.providers.soniox import SonioxProvider, format_soniox_transcript
from meeting_recorder.processing.transcription import create_transcription_provider

from ._fake_api import FakeApi, http_error

_TRANSCRIPT = {
    "id": "j1",
    "text": "Hi, I'm Dana. Hello Dana.",
    "tokens": [
        {"text": "Hi,", "start_ms": 1200, "speaker": "1"},
        {"text": " I'm", "start_ms": 1500, "speaker": "1"},
        {"text": " Da", "start_ms": 1700, "speaker": "1"},
        {"text": "na.", "start_ms": 1800, "speaker": "1"},
        {"text": " Hello", "start_ms": 4000, "speaker": "2"},
        {"text": " Dana.", "start_ms": 4300, "speaker": "2"},
    ],
}


def _routes(overrides=None):
    routes = {
        ("POST", "/files"): {"id": "f1"},
        ("POST", "/transcriptions"): {"id": "j1", "status": "queued"},
        ("GET", "/transcriptions/j1"): [
            {"id": "j1", "status": "processing"},
            {"id": "j1", "status": "completed", "audio_duration_ms": 1_800_000},
        ],
        ("GET", "/transcriptions/j1/transcript"): _TRANSCRIPT,
        ("DELETE", "/transcriptions/j1"): None,
        ("DELETE", "/files/f1"): None,
    }
    routes.update(overrides or {})
    return routes


def _provider(api, **kwargs):
    clock = iter(float(i) for i in range(1000))
    return SonioxProvider(
        api_key="sx-key",
        http_open=api,
        retry_sleep_fn=lambda _s: None,
        sleep_fn=lambda _s: None,
        monotonic_fn=lambda: next(clock),
        boundary_fn=lambda: "BND",
        **kwargs,
    )


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "recording.m4a"
    path.write_bytes(b"AUDIO")
    return path


class TestFormat:
    def test_tokens_are_concatenated_per_speaker(self):
        assert format_soniox_transcript(_TRANSCRIPT).splitlines() == [
            "[00:00:01] **Person 1:** Hi, I'm Dana.",
            "[00:00:04] **Person 2:** Hello Dana.",
        ]

    def test_tokens_without_speaker_join_current_turn(self):
        transcript = {
            "tokens": [
                {"text": "Hi.", "start_ms": 0, "speaker": "1"},
                {"text": " (laughs)", "start_ms": 900, "speaker": None},
            ]
        }
        assert format_soniox_transcript(transcript) == "[00:00:00] **Person 1:** Hi. (laughs)"

    def test_falls_back_to_text(self):
        assert format_soniox_transcript({"text": " plain ", "tokens": []}) == "plain"


class TestTranscribe:
    def test_full_flow_and_cleanup_order(self, audio):
        api = FakeApi(_routes())

        result = _provider(api).transcribe(audio)

        assert result.splitlines()[1] == "[00:00:04] **Person 2:** Hello Dana."
        assert api.methods_and_paths() == [
            ("POST", "/files"),
            ("POST", "/transcriptions"),
            ("GET", "/transcriptions/j1"),
            ("GET", "/transcriptions/j1"),
            ("GET", "/transcriptions/j1/transcript"),
            ("DELETE", "/transcriptions/j1"),
            ("DELETE", "/files/f1"),
        ]
        upload = api.calls[0][2]
        assert upload.get_header("Authorization") == "Bearer sx-key"
        assert upload.get_header("Content-type") == "multipart/form-data; boundary=BND"
        assert b'name="file"; filename="recording.m4a"' in upload.data
        assert b"Content-Type: audio/mp4" in upload.data
        create = json.loads(api.calls[1][2].data)
        assert create == {
            "model": "stt-async-v6",
            "file_id": "f1",
            "enable_speaker_diarization": True,
        }

    def test_job_error_raises_and_cleans_up(self, audio):
        failed = {"id": "j1", "status": "error", "error_message": "Unsupported audio"}
        api = FakeApi(_routes({("GET", "/transcriptions/j1"): failed}))

        with pytest.raises(RuntimeError, match="Soniox error: Unsupported audio"):
            _provider(api).transcribe(audio)
        assert api.methods_and_paths()[-2:] == [
            ("DELETE", "/transcriptions/j1"),
            ("DELETE", "/files/f1"),
        ]

    def test_failed_create_still_deletes_the_file(self, audio):
        api = FakeApi(
            _routes({("POST", "/transcriptions"): http_error(402, {"message": "No balance"})})
        )

        with pytest.raises(RuntimeError, match="Soniox error: No balance"):
            _provider(api).transcribe(audio)
        assert api.methods_and_paths()[-1] == ("DELETE", "/files/f1")
        assert ("DELETE", "/transcriptions/j1") not in api.methods_and_paths()

    def test_failed_cleanup_does_not_hide_the_transcript(self, audio):
        api = FakeApi(
            _routes(
                {
                    ("DELETE", "/transcriptions/j1"): http_error(409, {}),
                    ("DELETE", "/files/f1"): http_error(500, {}),
                }
            )
        )
        assert "Dana" in _provider(api).transcribe(audio)

    def test_reports_usage_from_audio_duration(self, audio):
        seen = []

        _provider(FakeApi(_routes()), on_usage=seen.append).transcribe(audio)

        [record] = seen
        assert (record.service, record.model, record.audio_seconds) == (
            "soniox",
            "stt-async-v6",
            1800.0,
        )
        assert record.cost_usd == pytest.approx(0.05)

    def test_wants_speaker_names(self):
        assert SonioxProvider.needs_speaker_names is True


def test_factory_builds_soniox_provider():
    provider = create_transcription_provider(
        {"transcription_service": "soniox", "soniox_api_key": "sx-key"}
    )
    assert isinstance(provider, SonioxProvider)
