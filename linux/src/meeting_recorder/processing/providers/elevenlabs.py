"""
ElevenLabsProvider: cloud transcription via ElevenLabs Scribe (speech-to-text).

Scribe separates speakers itself (diarization) and infers their names from the
conversation, so no transcription prompt is used. The word-level response is
converted into the same ``[HH:MM:SS] **Name:** text`` turns the Gemini prompt
produces, so transcript.md looks the same whichever service wrote it.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ...core.retry import retry_on_transient
from ..usage import OnUsage, new_record, report_usage

logger = logging.getLogger(__name__)

_URL = "https://api.elevenlabs.io/v1/speech-to-text"

# Request options: Scribe v3 with speaker diarization, speaker-name inference,
# sound tags such as (laughter) kept, and word timestamps for turn times.
_FORM_FIELDS = {
    "model_id": "scribe_v3",
    "diarize": "true",
    "infer_speaker_names": "true",
    "tag_audio_events": "true",
    "timestamps_granularity": "word",
}

_MIME_TYPES = {
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/opus",
    ".flac": "audio/flac",
    ".webm": "audio/webm",
    ".aac": "audio/aac",
}


def encode_multipart(
    fields: Mapping[str, str],
    filename: str,
    content: bytes,
    content_type: str,
    boundary: str,
) -> bytes:
    """Encode form ``fields`` plus one ``file`` part as multipart/form-data. Pure."""
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode()
        )
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {content_type}\r\n\r\n".encode()
    )
    parts.append(content)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts)


def format_scribe_transcript(response: Mapping[str, Any]) -> str:
    """Convert a Scribe response into ``[HH:MM:SS] **Name:** text`` turns. Pure.

    Consecutive words from one speaker form a turn stamped with its first word's
    start time. Speakers Scribe named keep that name; unnamed speakers become
    ``Person 1``, ``Person 2``... in order of first appearance. Sound tags stay
    inline, and items without a speaker join the current turn. A response with
    no word list (no diarization) falls back to its plain ``text``.
    """
    words = response.get("words") or []
    names = response.get("speaker_names") or {}
    labels: dict[str, str] = {}
    turns: list[tuple[str, float, list[str]]] = []

    def label_for(speaker: str) -> str:
        if speaker not in labels:
            name = names.get(speaker)
            unnamed = sum(1 for s in labels if not names.get(s))
            labels[speaker] = name if name else f"Person {unnamed + 1}"
        return labels[speaker]

    for word in words:
        if word.get("type") == "spacing":
            continue
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        speaker = word.get("speaker_id")
        if speaker is None and turns:
            turns[-1][2].append(text)
            continue
        label = label_for(str(speaker)) if speaker is not None else "Unknown"
        if turns and turns[-1][0] == label:
            turns[-1][2].append(text)
            continue
        turns.append((label, float(word.get("start") or 0.0), [text]))

    if not turns:
        return str(response.get("text") or "").strip()
    return "\n".join(
        f"[{_timestamp(start)}] **{label}:** {' '.join(texts)}" for label, start, texts in turns
    )


def _timestamp(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def _audio_seconds(response: Mapping[str, Any]) -> float | None:
    value = response.get("audio_duration_secs")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _error_detail(exc: urllib.error.HTTPError) -> str:
    """Extract ElevenLabs' error message (``detail`` as text or {message}), if any."""
    try:
        detail = json.loads(exc.read()).get("detail")
    except Exception:
        detail = None
    if isinstance(detail, dict):
        detail = detail.get("message") or detail.get("status")
    return str(detail) if detail else f"HTTP {exc.code}"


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
        body = encode_multipart(
            _FORM_FIELDS,
            audio_path.name,
            audio_path.read_bytes(),
            _MIME_TYPES.get(audio_path.suffix.lower(), "application/octet-stream"),
            boundary,
        )
        req = urllib.request.Request(
            _URL,
            data=body,
            headers={
                "xi-api-key": self._api_key,
                "Content-Type": f"multipart/form-data; boundary={boundary}",
            },
            method="POST",
        )

        def _do_request() -> Any:
            with self._http_open(req, timeout=self._timeout) as resp:
                return json.loads(resp.read())

        try:
            data = retry_on_transient(
                _do_request,
                description="ElevenLabs transcription",
                sleep_fn=self._retry_sleep,
            )
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"ElevenLabs error: {_error_detail(exc)}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(
                "Cannot reach ElevenLabs. Check your internet connection and try again."
            ) from exc
        except TimeoutError:
            raise RuntimeError(
                f"ElevenLabs did not respond within {self._timeout // 60} minutes. "
                "Try again, or raise the processing timeout in Settings."
            ) from None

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
