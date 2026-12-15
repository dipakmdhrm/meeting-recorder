"""
Shared HTTP plumbing for the cloud transcription providers (stdlib urllib only).

``send`` performs one request, retrying transient failures, and turns HTTP and
network errors into readable ``RuntimeError`` messages naming the service;
``poll_until`` waits for an async transcription job to finish.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TypeVar

from ...core.retry import retry_on_transient

logger = logging.getLogger(__name__)

T = TypeVar("T")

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


def audio_mime_type(path: Path) -> str:
    """Upload content type for an audio file, by extension."""
    return _MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")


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


def json_body(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(payload).encode()


def error_detail(exc: urllib.error.HTTPError) -> str:
    """The provider's error message from an HTTP error body, else ``HTTP <code>``.

    Understands the shapes the supported services use: ``detail`` (text or
    ``{message, status}``), ``error`` (text or ``{message}``), ``message`` and
    ``error_message``.
    """
    try:
        data = json.loads(exc.read())
    except Exception:
        data = None
    detail: Any = None
    if isinstance(data, dict):
        for key in ("detail", "error", "message", "error_message"):
            detail = data.get(key)
            if isinstance(detail, dict):
                detail = detail.get("message") or detail.get("status")
            if detail:
                break
    return str(detail) if detail else f"HTTP {exc.code}"


def send(
    http_open: Callable[..., Any],
    url: str,
    *,
    service: str,
    method: str = "GET",
    headers: Mapping[str, str] | None = None,
    data: bytes | None = None,
    timeout: float,
    retry_sleep: Callable[[float], None],
) -> Any:
    """Send one request and return its decoded JSON body (None when empty).

    Transient failures (network errors, 5xx, 429) are retried; other HTTP
    errors fail at once with ``"<service> error: <provider message>"``.
    """
    req = urllib.request.Request(url, data=data, headers=dict(headers or {}), method=method)

    def _do_request() -> Any:
        with http_open(req, timeout=timeout) as resp:
            body = resp.read()
        return json.loads(body) if body else None

    try:
        return retry_on_transient(
            _do_request, description=f"{service} {method} request", sleep_fn=retry_sleep
        )
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"{service} error: {error_detail(exc)}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Cannot reach {service}. Check your internet connection and try again."
        ) from exc
    except TimeoutError:
        raise RuntimeError(
            f"{service} did not respond within {int(timeout) // 60} minutes. "
            "Try again, or raise the processing timeout in Settings."
        ) from None


def poll_until(
    fetch: Callable[[], T],
    done: Callable[[T], bool],
    *,
    service: str,
    interval: float,
    timeout: float,
    sleep_fn: Callable[[float], None],
    monotonic_fn: Callable[[], float],
) -> T:
    """Call ``fetch`` every ``interval`` seconds until ``done(result)``; return it.

    Raises a ``RuntimeError`` naming ``service`` once ``timeout`` seconds pass.
    """
    deadline = monotonic_fn() + timeout
    while True:
        result = fetch()
        if done(result):
            return result
        if monotonic_fn() >= deadline:
            raise RuntimeError(
                f"{service} did not finish transcribing within {int(timeout) // 60} minutes. "
                "Try again, or raise the processing timeout in Settings."
            )
        sleep_fn(interval)


def best_effort(action: Callable[[], object], description: str) -> None:
    """Run a cleanup ``action``; log and swallow any failure."""
    try:
        action()
    except Exception as exc:
        logger.warning("Could not %s: %s", description, exc)
