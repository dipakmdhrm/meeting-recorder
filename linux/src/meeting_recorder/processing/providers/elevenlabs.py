"""
ElevenLabsProvider: cloud transcription via ElevenLabs Scribe (speech-to-text).

Scribe separates speakers itself (diarization) and infers their names from the
conversation, so no transcription prompt is used. The word-level response is
converted into the same ``[HH:MM:SS] **Name:** text`` turns the Gemini prompt
produces, so transcript.md looks the same whichever service wrote it.
"""

from __future__ import annotations

import logging
import time
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..usage import OnUsage, new_record, report_usage
from ._http import audio_mime_type, encode_multipart, send
from .diarized import Turn, format_turns

# Re-exported: callers and tests import the encoder from here.
__all__ = ["ElevenLabsProvider", "encode_multipart", "format_scribe_transcript"]

logger = logging.getLogger(__name__)

_URL = "https://api.elevenlabs.io/v1/speech-to-text"
_SERVICE = "ElevenLabs"

# Request options: Scribe v3 with speaker diarization, speaker-name inference,
# sound tags such as (laughter) kept, and word timestamps for turn times.
_FORM_FIELDS = {
    "model_id": "scribe_v3",
    "diarize": "true",
    "infer_speaker_names": "true",
    "tag_audio_events": "true",
    "timestamps_granularity": "word",
}


def format_scribe_transcript(response: Mapping[str, Any]) -> str:
    """Convert a Scribe response into ``[HH:MM:SS] **Name:** text`` turns. Pure.

    Consecutive words from one speaker form a turn stamped with its first word's
    start time. Speakers Scribe named keep that name; unnamed speakers become
    ``Person 1``, ``Person 2``... in order of first appearance. Sound tags stay
    inline, and items without a speaker join the current turn. A response with
    no word list (no diarization) falls back to its plain ``text``.
    """
    turns = [
        Turn(
            start_seconds=float(word.get("start") or 0.0),
            speaker=None if word.get("speaker_id") is None else str(word.get("speaker_id")),
            text=str(word.get("text") or ""),
        )
        for word in response.get("words") or []
        if word.get("type") != "spacing"
    ]
    transcript = format_turns(turns, response.get("speaker_names") or {})
    return transcript or str(response.get("text") or "").strip()


def _audio_seconds(response: Mapping[str, Any]) -> float | None:
    value = response.get("audio_duration_secs")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


class ElevenLabsProvider:
    """Transcribes audio with ElevenLabs Scribe, including speaker names."""

    def __init__(
        self,
        api_key: str,
        timeout_minutes: int = 5,
        http_open: Callable[..., Any] | None = None,
        retry_sleep_fn: Callable[[float], None] | None = None,
        boundary_fn: Callable[[], str] | None = None,
        on_usage: OnUsage | None = None,
    ) -> None:
        self._api_key = api_key
        self._timeout = timeout_minutes * 60
        # Injectable for tests, mirroring OllamaProvider.
        self._http_open = http_open or urllib.request.urlopen
        self._retry_sleep = retry_sleep_fn or time.sleep
        self._boundary = boundary_fn or (lambda: uuid.uuid4().hex)
        self._on_usage = on_usage

    def transcribe(
        self,
        audio_path: Path,
        on_status: Callable[[str], None] | None = None,
    ) -> str:
        """Upload ``audio_path`` to Scribe and return the formatted transcript."""
        if on_status:
            on_status("Transcribing with ElevenLabs Scribe…")

        boundary = self._boundary()
        data = send(
            self._http_open,
            _URL,
            service=_SERVICE,
            method="POST",
            headers={
                "xi-api-key": self._api_key,
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            data=encode_multipart(
                _FORM_FIELDS,
                audio_path.name,
                audio_path.read_bytes(),
                audio_mime_type(audio_path),
                boundary,
            ),
            timeout=self._timeout,
            retry_sleep=self._retry_sleep,
        )

        if not isinstance(data, dict):
            raise RuntimeError("ElevenLabs returned an invalid response format.")
        # Billed by audio length, even if the transcript turns out empty.
        report_usage(
            self._on_usage,
            lambda: new_record(
                "transcription",
                "elevenlabs",
                _FORM_FIELDS["model_id"],
                audio_seconds=_audio_seconds(data),
            ),
        )
        transcript = format_scribe_transcript(data)
        if not transcript:
            raise RuntimeError("ElevenLabs returned an empty transcript.")
        return transcript
