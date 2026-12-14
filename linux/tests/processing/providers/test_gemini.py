"""
Tests for the Gemini provider's response-extraction helper ``_require_text``.

The module imports the ``google.genai`` SDK lazily (inside functions), so this helper is
importable and testable without the SDK installed. These tests pin two behaviours:

- a normal (``STOP``) response is returned verbatim even when its output-token count is
  large — no "near 8192 limit" truncation *warning* is emitted (that stale heuristic was
  removed; current models all allow 65,536 output tokens and the app requests the full
  budget), and
- a genuine ``MAX_TOKENS`` finish still raises the hard truncation error.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from meeting_recorder.processing.providers.gemini import _require_text

_LOGGER_NAME = "meeting_recorder.processing.providers.gemini"


def _response(
    text: str,
    *,
    out_tokens: int = 100,
    finish_reason: object = "STOP",
    prompt_feedback: object = None,
) -> SimpleNamespace:
    usage = SimpleNamespace(
        prompt_token_count=1000,
        candidates_token_count=out_tokens,
        total_token_count=1000 + out_tokens,
    )
    candidate = SimpleNamespace(finish_reason=finish_reason)
    return SimpleNamespace(
        usage_metadata=usage,
        candidates=[candidate],
        text=text,
        prompt_feedback=prompt_feedback,
    )


def test_large_output_returns_text_without_truncation_warning(caplog):
    """A 13k-token STOP response is complete — return it, don't warn about a 8192 limit."""
    response = _response("  transcript body  ", out_tokens=13191)

    with caplog.at_level(logging.WARNING, logger=_LOGGER_NAME):
        result = _require_text(response, "transcription")

    assert result == "transcript body"
    # The removed heuristic used to log these; they must not reappear.
    assert "8192" not in caplog.text
    assert "truncat" not in caplog.text.lower()


def test_empty_text_raises():
    response = _response("", out_tokens=0)
    with pytest.raises(RuntimeError, match="returned no text"):
        _require_text(response, "transcription")


def test_max_tokens_finish_reason_still_raises():
    """The legitimate hard-truncation error (finish_reason == MAX_TOKENS) is preserved."""
    pytest.importorskip("google.genai")
    from google.genai import types

    response = _response("partial…", finish_reason=types.FinishReason.MAX_TOKENS)
    with pytest.raises(RuntimeError, match="truncated"):
        _require_text(response, "transcription")


# ── thinking level ────────────────────────────────────────────────────────────


from meeting_recorder.processing.providers.gemini import (  # noqa: E402
    GeminiProvider,
    _generate_config,
)
from meeting_recorder.processing.summarization import (  # noqa: E402
    create_summarization_provider,
)
from meeting_recorder.processing.transcription import (  # noqa: E402
    create_transcription_provider,
)


class _FakeModels:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return _response("output")


class _FakeFiles:
    def upload(self, **kwargs):
        from google.genai import types

        return SimpleNamespace(name="files/1", state=types.FileState.ACTIVE)


def _provider_with_fake_client(**kwargs) -> tuple[GeminiProvider, _FakeModels]:
    provider = GeminiProvider(api_key="AIza-test", **kwargs)
    models = _FakeModels()
    provider._client = SimpleNamespace(models=models, files=_FakeFiles())
    return provider, models


@pytest.mark.parametrize("level", ["low", "medium", "high"])
def test_generate_config_sends_explicit_thinking_level(level):
    config = _generate_config(60_000, level)
    assert config["thinking_config"] == {"thinking_level": level}


@pytest.mark.parametrize("level", ["default", "", "bogus"])
def test_generate_config_omits_thinking_for_model_default(level):
    assert "thinking_config" not in _generate_config(60_000, level)


def test_generate_config_includes_temperature_only_when_given():
    assert "temperature" not in _generate_config(60_000, "low")
    assert _generate_config(60_000, "low", temperature=0)["temperature"] == 0


def test_generate_config_keeps_output_budget_and_timeout():
    config = _generate_config(90_000, "low")
    assert config["max_output_tokens"] == 65_536
    assert config["http_options"] == {"timeout": 90_000}


def test_summarize_sends_thinking_level():
    provider, models = _provider_with_fake_client(thinking_level="medium")

    provider.summarize("a transcript")

    assert models.calls[0]["config"]["thinking_config"] == {"thinking_level": "medium"}


def test_transcribe_sends_thinking_level_and_temperature(tmp_path):
    pytest.importorskip("google.genai")
    audio = tmp_path / "recording.mp3"
    audio.write_bytes(b"fake")
    provider, models = _provider_with_fake_client(thinking_level="low")

    provider.transcribe(audio)

    config = models.calls[0]["config"]
    assert config["thinking_config"] == {"thinking_level": "low"}
    assert config["temperature"] == 0


def test_provider_defaults_to_low_thinking():
    provider, models = _provider_with_fake_client()

    provider.summarize("a transcript")

    assert models.calls[0]["config"]["thinking_config"] == {"thinking_level": "low"}


def test_factories_use_their_own_thinking_level():
    config = {
        "gemini_api_key": "AIza-test",
        "gemini_transcription_thinking_level": "high",
        "gemini_summarization_thinking_level": "default",
    }
    assert create_transcription_provider(config)._thinking_level == "high"
    assert create_summarization_provider(config)._thinking_level == "default"


@pytest.mark.parametrize("factory", [create_transcription_provider, create_summarization_provider])
def test_factories_default_to_low_thinking(factory):
    provider = factory({"gemini_api_key": "AIza-test"})
    assert provider._thinking_level == "low"


def test_default_config_sets_both_thinking_levels_to_low():
    from meeting_recorder.config.defaults import DEFAULT_CONFIG

    assert DEFAULT_CONFIG["gemini_transcription_thinking_level"] == "low"
    assert DEFAULT_CONFIG["gemini_summarization_thinking_level"] == "low"
    assert "gemini_thinking_level" not in DEFAULT_CONFIG
