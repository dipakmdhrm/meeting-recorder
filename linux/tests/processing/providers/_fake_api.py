"""A scripted fake for urllib's ``urlopen``, shared by the async provider tests."""

from __future__ import annotations

import io
import json
import urllib.error


class _Resp:
    def __init__(self, payload):
        self._body = b"" if payload is None else json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, payload):
    return urllib.error.HTTPError(
        "https://api", code, "err", {}, io.BytesIO(json.dumps(payload).encode())
    )


class FakeApi:
    """Routes ``(method, url suffix)`` to a payload, a list of payloads (consumed in
    order, the last one repeating) or an exception, and records every request."""

    def __init__(self, routes):
        self.routes = {key: list(v) if isinstance(v, list) else v for key, v in routes.items()}
        self.calls = []

    def __call__(self, req, timeout):
        method = req.get_method()
        self.calls.append((method, req.full_url, req))
        for (route_method, suffix), outcome in self.routes.items():
            if route_method != method or not req.full_url.endswith(suffix):
                continue
            if isinstance(outcome, list):
                outcome = outcome.pop(0) if len(outcome) > 1 else outcome[0]
            if isinstance(outcome, BaseException):
                raise outcome
            return _Resp(outcome)
        raise AssertionError(f"unexpected request {method} {req.full_url}")

    def methods_and_paths(self):
        return [(method, url.split("/v1")[-1].split("/v2")[-1]) for method, url, _ in self.calls]
