"""
SonioxProvider: cloud transcription via Soniox's async (file) API.

Flow: upload the audio as a file, create a transcription with speaker
diarization, poll it until it finishes, fetch the transcript, then delete the
transcription and the file (Soniox keeps both until deleted, and caps how many
an account may hold). Soniox numbers speakers 1, 2, 3... without names, so the
formatted transcript uses ``Person N`` labels and the pipeline runs a
speaker-name pass.
"""

from __future__ import annotations

import time
import urllib.request
import uuid
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ..usage import OnUsage, new_record, report_usage
from ._http import audio_mime_type, best_effort, encode_multipart, json_body, poll_until, send
from .diarized import Turn, format_turns

_BASE_URL = "https://api.soniox.com/v1"
_SERVICE = "Soniox"
_MODEL = "stt-async-v6"
_POLL_SECONDS = 3.0


def format_soniox_transcript(transcript: Mapping[str, Any]) -> str:
    """Convert a transcript's tokens into ``[HH:MM:SS] **Person N:** text`` turns. Pure.

    Tokens carry their own leading spaces, so a speaker's consecutive tokens are
    concatenated as-is; each turn is stamped with its first token's ``start_ms``.
    Falls back to the plain ``text`` when there are no tokens.
    """
    turns: list[Turn] = []
    speaker: str | None = None
    start = 0.0
    parts: list[str] = []
    for token in transcript.get("tokens") or []:
        if not isinstance(token, Mapping):
            continue
        token_speaker = token.get("speaker")
        label = None if token_speaker is None else str(token_speaker)
        if parts and label is not None and label != speaker:
            turns.append(Turn(start, speaker, "".join(parts)))
            parts = []
        if not parts:
            speaker = label if label is not None else speaker
            start = float(token.get("start_ms") or 0) / 1000
        parts.append(str(token.get("text") or ""))
    if parts:
        turns.append(Turn(start, speaker, "".join(parts)))
    return format_turns(turns) or str(transcript.get("text") or "").strip()


def _audio_seconds(job: Mapping[str, Any]) -> float | None:
    value = job.get("audio_duration_ms")
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return value / 1000


class SonioxProvider:
    """Transcribes audio with Soniox, with speaker diarization."""

    # Soniox doesn't name speakers; the pipeline fills names in afterwards.
    needs_speaker_names = True

    def __init__(
        self,
        api_key: str,
        timeout_minutes: int = 5,
        http_open: Callable[..., Any] | None = None,
        retry_sleep_fn: Callable[[float], None] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        monotonic_fn: Callable[[], float] | None = None,
        boundary_fn: Callable[[], str] | None = None,
        on_usage: OnUsage | None = None,
    ) -> None:
        self._api_key = api_key
        self._timeout = timeout_minutes * 60
        # Injectable for tests, mirroring the other HTTP providers.
        self._http_open = http_open or urllib.request.urlopen
        self._retry_sleep = retry_sleep_fn or time.sleep
        self._sleep = sleep_fn or time.sleep
        self._monotonic = monotonic_fn or time.monotonic
        self._boundary = boundary_fn or (lambda: uuid.uuid4().hex)
        self._on_usage = on_usage

    def transcribe(
        self,
        audio_path: Path,
        on_status: Callable[[str], None] | None = None,
    ) -> str:
        """Transcribe ``audio_path`` and return the formatted transcript."""
        if on_status:
            on_status("Uploading audio to Soniox…")
        boundary = self._boundary()
        uploaded = self._request(
            "POST",
            "/files",
            data=encode_multipart(
                {}, audio_path.name, audio_path.read_bytes(), audio_mime_type(audio_path), boundary
            ),
            content_type=f"multipart/form-data; boundary={boundary}",
        )
        file_id = uploaded.get("id") if isinstance(uploaded, dict) else None
        if not isinstance(file_id, str):
            raise RuntimeError("Soniox returned an invalid upload response.")

        try:
            return self._transcribe_file(file_id, on_status)
        finally:
            best_effort(
                lambda: self._request("DELETE", f"/files/{file_id}"),
                "delete the Soniox file",
            )

    def _transcribe_file(self, file_id: str, on_status: Callable[[str], None] | None) -> str:
        job = self._request(
            "POST",
            "/transcriptions",
            data=json_body(
                {"model": _MODEL, "file_id": file_id, "enable_speaker_diarization": True}
            ),
        )
        job_id = job.get("id") if isinstance(job, dict) else None
        if not isinstance(job_id, str):
            raise RuntimeError("Soniox returned an invalid transcription response.")

        try:
            if on_status:
                on_status("Transcribing with Soniox…")
            job = poll_until(
                lambda: self._request("GET", f"/transcriptions/{job_id}"),
                lambda j: isinstance(j, dict) and j.get("status") in ("completed", "error"),
                service=_SERVICE,
                interval=_POLL_SECONDS,
                timeout=self._timeout,
                sleep_fn=self._sleep,
                monotonic_fn=self._monotonic,
            )
            if job.get("status") == "error":
                reason = job.get("error_message") or job.get("error_type") or "transcription failed"
                raise RuntimeError(f"Soniox error: {reason}")
            report_usage(
                self._on_usage,
                lambda: new_record(
                    "transcription", "soniox", _MODEL, audio_seconds=_audio_seconds(job)
                ),
            )
            transcript = self._request("GET", f"/transcriptions/{job_id}/transcript")
            text = format_soniox_transcript(transcript) if isinstance(transcript, dict) else ""
            if not text:
                raise RuntimeError("Soniox returned an empty transcript.")
            return text
        finally:
            # Delete the transcription before its file (Soniox's documented order).
            best_effort(
                lambda: self._request("DELETE", f"/transcriptions/{job_id}"),
                "delete the Soniox transcription",
            )

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: bytes | None = None,
        content_type: str = "application/json",
    ) -> Any:
        headers = {"Authorization": f"Bearer {self._api_key}"}
        if data is not None:
            headers["Content-Type"] = content_type
        return send(
            self._http_open,
            _BASE_URL + path,
            service=_SERVICE,
            method=method,
            headers=headers,
            data=data,
            timeout=self._timeout,
            retry_sleep=self._retry_sleep,
        )
