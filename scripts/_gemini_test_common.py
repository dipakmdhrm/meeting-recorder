"""
Shared helpers for the Gemini pipeline test scripts (``test-*-gemini.py``).

These scripts drive the Linux app's real processing pipeline headlessly so you can compare
Gemini models on your own audio/prompts. This module wires ``linux/src`` onto the import
path, loads the app config (resolving the keyring API key and prompt defaults), creates a
timestamped output directory under ``<repo>/tmp/``, and writes a ``run-info.txt`` summary.

Not a test script itself — it has no ``__main__``.
"""

from __future__ import annotations

import functools
import logging
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

# Repo layout: <repo>/scripts/_gemini_test_common.py -> <repo>/linux/src is the package root.
REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC = REPO_ROOT / "linux" / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))


def _require_google_genai() -> None:
    """Fail early with an actionable hint if the Gemini SDK isn't importable."""
    try:
        import google.genai  # noqa: F401
    except ImportError:
        sys.exit(
            "error: the 'google-genai' package is not installed in this Python.\n"
            "Run these scripts with the app's virtualenv (the one the applet uses), or:\n"
            "    pip install google-genai"
        )


def load_gemini_config(overrides: dict[str, Any]) -> dict[str, Any]:
    """Load the app config, force the Gemini backend, and apply CLI model overrides.

    ``overrides`` values that are ``None`` are ignored (the config/default wins), so a
    caller can pass ``{"gemini_transcription_model": args.model}`` unconditionally.
    """
    _require_google_genai()
    from meeting_recorder.config import settings

    config = settings.load()

    # These are the *Gemini* test scripts — always exercise the Gemini providers,
    # regardless of what the installed app is currently configured to use.
    config["transcription_service"] = "gemini"
    config["summarization_service"] = "gemini"
    # Full-pipeline runs should be exactly transcription + summarization: skip the
    # app's auto-title step, which renames the meeting directory on disk.
    config["auto_title"] = False

    for key, value in overrides.items():
        if value is not None:
            config[key] = value

    if not config.get("gemini_api_key"):
        sys.exit(
            "error: no Gemini API key available.\n"
            "The app stores it in the keyring (config.json holds '@keyring'), which needs the\n"
            "'secretstorage' module — your system python3 likely lacks it. Run with the app's\n"
            "venv instead, e.g.:\n"
            "    /opt/meeting-recorder/venv/bin/python scripts/test-full-gemini.py ...\n"
            "Or make sure the login keyring is unlocked, or set a plaintext gemini_api_key in\n"
            "config.json."
        )

    return config


# One entry per Gemini SDK call made in this process, filled by ``enable_diagnostics``.
_calls: list[dict[str, Any]] = []


def enable_diagnostics(thinking_level: str | None = None) -> None:
    """Turn on INFO logging and record the timing and token usage of every Gemini SDK call.

    The provider logs token usage and retry warnings through ``logging``, which stays silent
    unless configured. The recorder also captures what that log line omits: thinking tokens
    and ``model_version``, the concrete model that served the request (useful for aliases).
    Failed calls are recorded too, so transient-error retries show up as extra entries.

    ``thinking_level`` (e.g. ``"low"``), when given, is added to every ``generate_content``
    request, so models can be compared at a fixed thinking level without changing app code.
    """
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    from google.genai import files, models

    _record_calls(files.Files, "upload")
    _record_calls(models.Models, "generate_content", thinking_level)


def _record_calls(cls: type, name: str, thinking_level: str | None = None) -> None:
    original = getattr(cls, name)

    @functools.wraps(original)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        entry: dict[str, Any] = {"call": name}
        if "model" in kwargs:
            entry["model"] = kwargs["model"]
        if thinking_level:
            config = dict(kwargs.get("config") or {})
            config["thinking_config"] = {"thinking_level": thinking_level}
            kwargs["config"] = config
            entry["thinking_level"] = thinking_level
        started = time.monotonic()
        try:
            result = original(self, *args, **kwargs)
        except Exception as exc:
            entry["seconds"] = f"{time.monotonic() - started:.1f}"
            entry["error"] = repr(exc)
            _calls.append(entry)
            raise
        entry["seconds"] = f"{time.monotonic() - started:.1f}"
        _calls.append(entry)
        usage = getattr(result, "usage_metadata", None)
        if usage is None:
            return result
        entry["model_version"] = getattr(result, "model_version", None)
        entry["input_tokens"] = usage.prompt_token_count
        entry["output_tokens"] = usage.candidates_token_count
        entry["thinking_tokens"] = usage.thoughts_token_count
        entry["cached_tokens"] = usage.cached_content_token_count
        entry["total_tokens"] = usage.total_token_count
        return result

    setattr(cls, name, wrapper)


def call_summary() -> dict[str, str]:
    """Return the recorded SDK calls as ``run-info.txt`` lines (``call_1``, ``call_2``, ...)."""
    return {
        f"call_{i}": ", ".join(f"{key}={value}" for key, value in call.items())
        for i, call in enumerate(_calls, start=1)
    }


def make_run_dir() -> Path:
    """Create and return ``<repo>/tmp/test-YYYYMMDD-HHMMSS/`` (anchored to the repo root)."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir = REPO_ROOT / "tmp" / f"test-{stamp}"
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


def prompt_source(config: dict[str, Any], key: str) -> str:
    """Report whether a prompt is the user's custom text or the built-in default."""
    return "custom (from config)" if (config.get(key) or "").strip() else "built-in default"


def write_run_info(run_dir: Path, lines: dict[str, Any]) -> None:
    """Write a human-readable ``run-info.txt`` summarising the run."""
    body = "\n".join(f"{label}: {value}" for label, value in lines.items())
    (run_dir / "run-info.txt").write_text(body + "\n", encoding="utf-8")


def status_printer(prefix: str):
    """Return an ``on_status`` callback that prints progress with a stage prefix."""

    def _emit(message: str) -> None:
        print(f"  [{prefix}] {message}", flush=True)

    return _emit
