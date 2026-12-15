"""Tests for the shared provider HTTP helpers (no network)."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from meeting_recorder.processing.providers._http import (
    best_effort,
    error_detail,
    poll_until,
    send,
)


class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code, body):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return urllib.error.HTTPError("https://x", code, "err", {}, io.BytesIO(raw))


def _send(http_open):
    return send(http_open, "https://x/y", service="Svc", timeout=120, retry_sleep=lambda _s: None)


class TestSend:
    def test_decodes_json(self):
        assert _send(lambda req, timeout: _Resp(b'{"a": 1}')) == {"a": 1}

    def test_empty_body_is_none(self):
        assert _send(lambda req, timeout: _Resp(b"")) is None

    def test_client_error_names_service_and_message(self):
        def fail(req, timeout):
            raise _http_error(401, {"error": "Invalid API key"})

        with pytest.raises(RuntimeError, match="Svc error: Invalid API key"):
            _send(fail)

    def test_server_error_is_retried(self):
        calls = []

        def flaky(req, timeout):
            calls.append(1)
            if len(calls) == 1:
                raise _http_error(503, {})
            return _Resp(b"{}")

        assert _send(flaky) == {}
        assert len(calls) == 2

    def test_unreachable(self):
        def down(req, timeout):
            raise urllib.error.URLError("no route")

        with pytest.raises(RuntimeError, match="Cannot reach Svc"):
            _send(down)

    def test_timeout(self):
        def slow(req, timeout):
            raise TimeoutError()

        with pytest.raises(RuntimeError, match="Svc did not respond within 2 minutes"):
            send(slow, "https://x", service="Svc", timeout=120, retry_sleep=lambda _s: None)


@pytest.mark.parametrize(
    "body, expected",
    [
        ({"detail": "text detail"}, "text detail"),
        ({"detail": {"message": "nested", "status": "s"}}, "nested"),
        ({"error": {"message": "nested error"}}, "nested error"),
        ({"message": "plain message"}, "plain message"),
        ({"error_message": "em"}, "em"),
        ({}, "HTTP 400"),
        (b"not json", "HTTP 400"),
    ],
)
def test_error_detail(body, expected):
    assert error_detail(_http_error(400, body)) == expected


class TestPollUntil:
    def test_returns_when_done(self):
        results = iter(["queued", "processing", "completed"])
        slept = []

        status = poll_until(
            lambda: next(results),
            lambda s: s == "completed",
            service="Svc",
            interval=3,
            timeout=60,
            sleep_fn=slept.append,
            monotonic_fn=lambda: 0.0,
        )

        assert status == "completed"
        assert slept == [3, 3]

    def test_times_out(self):
        clock = iter([0.0, 30.0, 61.0])
        with pytest.raises(RuntimeError, match="Svc did not finish transcribing within 1 minutes"):
            poll_until(
                lambda: "processing",
                lambda s: s == "completed",
                service="Svc",
                interval=3,
                timeout=60,
                sleep_fn=lambda _s: None,
                monotonic_fn=lambda: next(clock),
            )


def test_best_effort_swallows_failures():
    def boom():
        raise OSError("gone")

    best_effort(boom, "clean up")  # no exception
