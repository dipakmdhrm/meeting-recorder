"""
AssemblyAIProvider: cloud transcription via AssemblyAI's pre-recorded audio API.

Flow: upload the audio, create a transcription job with speaker labels, poll it
until it finishes, then delete it from AssemblyAI (which also deletes the
upload). AssemblyAI labels speakers A, B, C... without names, so the formatted
transcript uses ``Person N`` labels and the pipeline runs a speaker-name pass.
"""

from __future__ import annotations

import time
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ...config.defaults import DEFAULT_ASSEMBLYAI_MODEL
from ..usage import OnUsage, new_record, report_usage
from ._http import best_effort, json_body, poll_until, send
from .diarized import Turn, format_turns

_BASE_URL = "https://api.assemblyai.com/v2"
_SERVICE = "AssemblyAI"
_POLL_SECONDS = 3.0

# STT-3.7 covers 32 languages; listing Universal-2 after it is AssemblyAI's
# documented fallback for audio in any other language.
_FALLBACK_MODEL = "universal-2"


def transcript_request(audio_url: str, model: str) -> dict[str, Any]:
    """Body for ``POST /v2/transcript``. Pure."""
    models = [model] if model == _FALLBACK_MODEL else [model, _FALLBACK_MODEL]
    return {
        "audio_url": audio_url,
        "speech_models": models,
        "speaker_labels": True,
        "language_detection": True,
    }


def format_assemblyai_transcript(result: Mapping[str, Any]) -> str:
    """Convert a completed transcript into ``[HH:MM:SS] **Person N:** text`` turns. Pure.

    Uses ``utterances`` (one per speaker turn; ``start`` in milliseconds); falls
    back to the plain ``text`` when there are none.
    """
    turns = [
        Turn(
            start_seconds=float(u.get("start") or 0) / 1000,
            speaker=None if u.get("speaker") is None else str(u.get("speaker")),
            text=str(u.get("text") or ""),
        )
        for u in result.get("utterances") or []
        if isinstance(u, Mapping)
    ]
    return format_turns(turns) or str(result.get("text") or "").strip()


def _audio_seconds(result: Mapping[str, Any]) -> float | None:
    value = result.get("audio_duration")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


class AssemblyAIProvider:
    """Transcribes audio with AssemblyAI, with speaker labels."""

    # AssemblyAI doesn't name speakers; the pipeline fills names in afterwards.
    needs_speaker_names = True

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_ASSEMBLYAI_MODEL,
        timeout_minutes: int = 5,
        http_open: Callable[..., Any] | None = None,
        retry_sleep_fn: Callable[[float], None] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        monotonic_fn: Callable[[], float] | None = None,
        on_usage: OnUsage | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._timeout = timeout_minutes * 60
        # Injectable for tests, mirroring the other HTTP providers.
        self._http_open = http_open or urllib.request.urlopen
        self._retry_sleep = retry_sleep_fn or time.sleep
        self._sleep = sleep_fn or time.sleep
        self._monotonic = monotonic_fn or time.monotonic
        self._on_usage = on_usage

    def transcribe(
        self,
        audio_path: Path,
        on_status: Callable[[str], None] | None = None,
    ) -> str:
        """Transcribe ``audio_path`` and return the formatted transcript."""
        if on_status:
            on_status("Uploading audio to AssemblyAI…")
        upload = self._request(
            "POST",
            "/upload",
            data=audio_path.read_bytes(),
            content_type="application/octet-stream",
        )
        audio_url = upload.get("upload_url") if isinstance(upload, dict) else None
        if not isinstance(audio_url, str):
            raise RuntimeError("AssemblyAI returned an invalid upload response.")

        job = self._request(
            "POST", "/transcript", data=json_body(transcript_request(audio_url, self._model))
        )
        job_id = job.get("id") if isinstance(job, dict) else None
        if not isinstance(job_id, str):
            raise RuntimeError("AssemblyAI returned an invalid transcription response.")

        try:
            if on_status:
                on_status("Transcribing with AssemblyAI…")
            result = poll_until(
                lambda: self._request("GET", f"/transcript/{job_id}"),
                lambda r: isinstance(r, dict) and r.get("status") in ("completed", "error"),
                service=_SERVICE,
                interval=_POLL_SECONDS,
                timeout=self._timeout,
                sleep_fn=self._sleep,
                monotonic_fn=self._monotonic,
            )
            if result.get("status") == "error":
                raise RuntimeError(
                    f"AssemblyAI error: {result.get('error') or 'transcription failed'}"
                )
            report_usage(
                self._on_usage,
                lambda: new_record(
                    "transcription",
                    "assemblyai",
                    self._model,
                    audio_seconds=_audio_seconds(result),
                ),
            )
            transcript = format_assemblyai_transcript(result)
            if not transcript:
                raise RuntimeError("AssemblyAI returned an empty transcript.")
            return transcript
        finally:
            # Deleting the transcript also deletes the uploaded audio.
            best_effort(
                lambda: self._request("DELETE", f"/transcript/{job_id}"),
                "delete the AssemblyAI transcript",
            )

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: bytes | None = None,
        content_type: str = "application/json",
    ) -> Any:
        headers = {"authorization": self._api_key}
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
