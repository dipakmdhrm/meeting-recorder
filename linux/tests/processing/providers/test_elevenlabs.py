"""Tests for the ElevenLabs Scribe transcription provider (no network)."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from meeting_recorder.processing.providers.elevenlabs import (
    ElevenLabsProvider,
    encode_multipart,
    format_scribe_transcript,
)
from meeting_recorder.processing.transcription import create_transcription_provider


def _word(text, speaker="speaker_0", start=0.0, kind="word"):
    return {"text": text, "speaker_id": speaker, "start": start, "type": kind}


def _space(speaker="speaker_0"):
    return {"text": " ", "speaker_id": speaker, "start": 0.0, "type": "spacing"}


# ── format_scribe_transcript ──────────────────────────────────────────────────


class TestFormatScribeTranscript:
    def test_groups_words_into_named_turns(self):
        response = {
            "speaker_names": {"speaker_0": "Marques", "speaker_1": "Andrew"},
            "words": [
                _word("Yo,", start=1.2),
                _space(),
                _word("I'm", start=1.5),
                _space(),
                _word("Marques.", start=1.8),
                _word("I'm", "speaker_1", start=10.0),
                _space("speaker_1"),
                _word("Andrew.", "speaker_1", start=10.3),
                _word("Yeah.", start=12.9),
            ],
        }
        assert format_scribe_transcript(response) == (
            "[00:00:01] **Marques:** Yo, I'm Marques.\n"
            "[00:00:10] **Andrew:** I'm Andrew.\n"
            "[00:00:12] **Marques:** Yeah."
        )

    def test_unnamed_speakers_become_person_n_in_order_of_first_speech(self):
        response = {
            "speaker_names": {"speaker_1": "David"},
            "words": [
                _word("Hi.", "speaker_2", start=0.0),
                _word("Hello.", "speaker_1", start=1.0),
                _word("Hey.", "speaker_0", start=2.0),
                _word("Again.", "speaker_2", start=3.0),
            ],
        }
        assert format_scribe_transcript(response).splitlines() == [
            "[00:00:00] **Person 1:** Hi.",
            "[00:00:01] **David:** Hello.",
            "[00:00:02] **Person 2:** Hey.",
            "[00:00:03] **Person 1:** Again.",
        ]

    def test_missing_speaker_names_map_uses_person_labels(self):
        response = {"words": [_word("Hi.", "speaker_0"), _word("Yo.", "speaker_1", start=2.0)]}
        assert format_scribe_transcript(response).splitlines() == [
            "[00:00:00] **Person 1:** Hi.",
            "[00:00:02] **Person 2:** Yo.",
        ]

    def test_sound_tags_stay_inline(self):
        response = {
            "speaker_names": {"speaker_0": "Marques"},
            "words": [
                _word("[intro music]", kind="audio_event"),
                _word("Yo.", start=1.0),
            ],
        }
        assert format_scribe_transcript(response) == "[00:00:00] **Marques:** [intro music] Yo."

    def test_item_without_speaker_joins_current_turn(self):
        response = {
            "speaker_names": {"speaker_0": "Marques"},
            "words": [_word("Yo."), _word("[laughs]", speaker=None, kind="audio_event")],
        }
        assert format_scribe_transcript(response) == "[00:00:00] **Marques:** Yo. [laughs]"

    def test_leading_item_without_speaker_is_unknown(self):
        response = {"words": [_word("[music]", speaker=None, kind="audio_event")]}
        assert format_scribe_transcript(response) == "[00:00:00] **Unknown:** [music]"

    def test_timestamps_beyond_an_hour(self):
        response = {"words": [_word("Late.", start=3725.9)]}
        assert format_scribe_transcript(response).startswith("[01:02:05]")

    def test_falls_back_to_plain_text_without_words(self):
        assert format_scribe_transcript({"text": "  plain transcript  "}) == "plain transcript"

    def test_empty_response_gives_empty_string(self):
        assert format_scribe_transcript({}) == ""


# ── encode_multipart ──────────────────────────────────────────────────────────


def test_encode_multipart_contains_fields_file_and_terminator():
    body = encode_multipart({"model_id": "scribe_v3"}, "a.mp3", b"AUDIO", "audio/mpeg", "BND")
    assert body.startswith(b"--BND\r\n")
    assert b'name="model_id"\r\n\r\nscribe_v3\r\n' in body
    assert b'name="file"; filename="a.mp3"\r\nContent-Type: audio/mpeg\r\n\r\nAUDIO' in body
    assert body.endswith(b"\r\n--BND--\r\n")


# ── provider ──────────────────────────────────────────────────────────────────


class _Response:
    def __init__(self, payload):
        self._payload = payload

    def read(self):
        return json.dumps(self._payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeHttp:
    """Records requests; replays a queue of payloads or exceptions."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, req, timeout):
        self.requests.append((req, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return _Response(outcome)


def _http_error(code, payload):
    return urllib.error.HTTPError(
        "https://api.elevenlabs.io/v1/speech-to-text",
        code,
        "error",
        {},
        io.BytesIO(json.dumps(payload).encode()),
    )


_OK = {
    "speaker_names": {"speaker_0": "Marques"},
    "words": [_word("Yo.", start=1.0)],
}


def _provider(http, **kwargs):
    return ElevenLabsProvider(
        api_key="sk_test",
        http_open=http,
        retry_sleep_fn=lambda _s: None,
        boundary_fn=lambda: "BND",
        **kwargs,
    )


@pytest.fixture
def audio(tmp_path):
    path = tmp_path / "recording.mp3"
    path.write_bytes(b"AUDIO")
    return path


class TestElevenLabsProvider:
    def test_sends_scribe_request(self, audio):
        http = FakeHttp(_OK)

        _provider(http, timeout_minutes=7).transcribe(audio)

        req, timeout = http.requests[0]
        assert req.full_url == "https://api.elevenlabs.io/v1/speech-to-text"
        assert req.get_method() == "POST"
        assert req.get_header("Xi-api-key") == "sk_test"
        assert req.get_header("Content-type") == "multipart/form-data; boundary=BND"
        assert timeout == 7 * 60
        for field, value in (
            ("model_id", "scribe_v3"),
            ("diarize", "true"),
            ("infer_speaker_names", "true"),
            ("tag_audio_events", "true"),
            ("timestamps_granularity", "word"),
        ):
            assert f'name="{field}"\r\n\r\n{value}\r\n'.encode() in req.data
        assert b'filename="recording.mp3"\r\nContent-Type: audio/mpeg' in req.data

    def test_m4a_is_sent_as_audio_mp4(self, tmp_path):
        path = tmp_path / "recording.m4a"
        path.write_bytes(b"AUDIO")
        http = FakeHttp(_OK)

        _provider(http).transcribe(path)

        assert b"Content-Type: audio/mp4" in http.requests[0][0].data

    def test_returns_formatted_transcript_and_reports_status(self, audio):
        statuses = []

        result = _provider(FakeHttp(_OK)).transcribe(audio, on_status=statuses.append)

        assert result == "[00:00:01] **Marques:** Yo."
        assert statuses and "ElevenLabs" in statuses[0]

    def test_client_error_fails_immediately_with_api_message(self, audio):
        http = FakeHttp(
            _http_error(401, {"detail": {"status": "invalid_api_key", "message": "Bad key"}})
        )

        with pytest.raises(RuntimeError, match="ElevenLabs error: Bad key"):
            _provider(http).transcribe(audio)
        assert len(http.requests) == 1

    def test_string_detail_is_surfaced(self, audio):
        http = FakeHttp(_http_error(422, {"detail": "Unsupported file"}))

        with pytest.raises(RuntimeError, match="Unsupported file"):
            _provider(http).transcribe(audio)

    def test_server_error_is_retried(self, audio):
        http = FakeHttp(_http_error(503, {"detail": "busy"}), _OK)

        assert _provider(http).transcribe(audio) == "[00:00:01] **Marques:** Yo."
        assert len(http.requests) == 2

    def test_unreachable_host(self, audio):
        http = FakeHttp(urllib.error.URLError("no route"))

        with pytest.raises(RuntimeError, match="Cannot reach ElevenLabs"):
            _provider(http).transcribe(audio)

    def test_empty_transcript_is_an_error(self, audio):
        with pytest.raises(RuntimeError, match="empty transcript"):
            _provider(FakeHttp({"words": []})).transcribe(audio)

    def test_non_object_response_is_an_error(self, audio):
        with pytest.raises(RuntimeError, match="invalid response"):
            _provider(FakeHttp(["not", "an", "object"])).transcribe(audio)


def test_factory_builds_elevenlabs_provider():
    provider = create_transcription_provider(
        {
            "transcription_service": "elevenlabs",
            "elevenlabs_api_key": "sk_test",
            "llm_request_timeout_minutes": 10,
        }
    )
    assert isinstance(provider, ElevenLabsProvider)
    assert provider._api_key == "sk_test"
    assert provider._timeout == 600


class TestUsage:
    def test_reports_audio_length_and_cost(self, audio):
        seen = []
        provider = _provider(FakeHttp({**_OK, "audio_duration_secs": 1800.0}), on_usage=seen.append)

        provider.transcribe(audio)

        [record] = seen
        assert (record.stage, record.service, record.model) == (
            "transcription",
            "elevenlabs",
            "scribe_v3",
        )
        assert record.audio_seconds == 1800.0
        assert record.cost_usd == pytest.approx(0.10)

    def test_empty_transcript_is_still_recorded(self, audio):
        seen = []
        provider = _provider(
            FakeHttp({"words": [], "audio_duration_secs": 5}), on_usage=seen.append
        )

        with pytest.raises(RuntimeError):
            provider.transcribe(audio)
        assert len(seen) == 1

    def test_failing_sink_does_not_break_transcription(self, audio):
        def broken(_record):
            raise OSError("disk full")

        provider = _provider(FakeHttp(_OK), on_usage=broken)
        assert provider.transcribe(audio) == "[00:00:01] **Marques:** Yo."
