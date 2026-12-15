"""Tests for the pure API-key pre-flight and warning helpers."""

import pytest

from meeting_recorder.config.settings import (
    api_key_error,
    elevenlabs_key_warning,
    gemini_key_warning,
    missing_transcription_key_warning,
)

VALID_KEY = "AIza" + "x" * 35


class TestGeminiKeyWarning:
    def test_no_warning_for_plausible_key(self):
        cfg = {"transcription_service": "gemini", "gemini_api_key": VALID_KEY}
        assert gemini_key_warning(cfg) is None

    def test_warns_when_gemini_selected_but_key_empty(self):
        cfg = {"transcription_service": "gemini", "gemini_api_key": ""}
        assert "no API key" in (gemini_key_warning(cfg) or "")

    def test_warns_on_malformed_key(self):
        cfg = {
            "transcription_service": "gemini",
            "gemini_api_key": "sk-somethingelse123456789012345678",
        }
        warning = gemini_key_warning(cfg)
        assert warning is not None and "AIza" in warning

    def test_warns_on_too_short_key(self):
        cfg = {"summarization_service": "gemini", "gemini_api_key": "AIzaShort"}
        assert gemini_key_warning(cfg) is not None

    def test_no_warning_when_gemini_not_used(self):
        cfg = {
            "transcription_service": "whisper",
            "summarization_service": "ollama",
            "gemini_api_key": "",
        }
        assert gemini_key_warning(cfg) is None

    def test_defaults_treat_missing_services_as_gemini(self):
        # An empty config means gemini/gemini (the shipped defaults).
        assert gemini_key_warning({}) is not None

    def test_key_is_stripped_before_checking(self):
        cfg = {"transcription_service": "gemini", "gemini_api_key": f"  {VALID_KEY}  "}
        assert gemini_key_warning(cfg) is None


VALID_ELEVENLABS_KEY = "sk_" + "a" * 48


class TestElevenLabsKeyWarning:
    def test_no_warning_for_plausible_key(self):
        cfg = {"transcription_service": "elevenlabs", "elevenlabs_api_key": VALID_ELEVENLABS_KEY}
        assert elevenlabs_key_warning(cfg) is None

    def test_warns_when_selected_but_key_empty(self):
        cfg = {"transcription_service": "elevenlabs", "elevenlabs_api_key": "  "}
        assert "no API key" in (elevenlabs_key_warning(cfg) or "")

    def test_warns_on_malformed_key(self):
        cfg = {"transcription_service": "elevenlabs", "elevenlabs_api_key": VALID_KEY}
        warning = elevenlabs_key_warning(cfg)
        assert warning is not None and "sk_" in warning

    def test_no_warning_when_not_selected(self):
        cfg = {"transcription_service": "gemini", "elevenlabs_api_key": ""}
        assert elevenlabs_key_warning(cfg) is None


class TestApiKeyError:
    def test_gemini_default_without_key(self):
        assert "Gemini" in (api_key_error({}) or "")

    def test_elevenlabs_transcription_needs_its_key(self):
        cfg = {
            "transcription_service": "elevenlabs",
            "summarization_service": "gemini",
            "gemini_api_key": VALID_KEY,
            "elevenlabs_api_key": "",
        }
        assert "ElevenLabs" in (api_key_error(cfg) or "")

    def test_elevenlabs_with_both_keys_is_ok(self):
        cfg = {
            "transcription_service": "elevenlabs",
            "summarization_service": "gemini",
            "gemini_api_key": VALID_KEY,
            "elevenlabs_api_key": VALID_ELEVENLABS_KEY,
        }
        assert api_key_error(cfg) is None

    def test_elevenlabs_with_ollama_needs_no_gemini_key(self):
        cfg = {
            "transcription_service": "elevenlabs",
            "summarization_service": "ollama",
            "elevenlabs_api_key": VALID_ELEVENLABS_KEY,
        }
        assert api_key_error(cfg) is None

    def test_elevenlabs_key_not_required_for_other_services(self):
        cfg = {"transcription_service": "gemini", "gemini_api_key": VALID_KEY}
        assert api_key_error(cfg) is None


class TestAssemblyAIAndSonioxKeys:
    @pytest.mark.parametrize(
        "service, field, name",
        [
            ("assemblyai", "assemblyai_api_key", "AssemblyAI"),
            ("soniox", "soniox_api_key", "Soniox"),
        ],
    )
    def test_missing_key_blocks_recording(self, service, field, name):
        cfg = {
            "transcription_service": service,
            "summarization_service": "gemini",
            "gemini_api_key": VALID_KEY,
            field: "",
        }
        assert api_key_error(cfg) == f"{name} API key is not configured. Please open Settings."
        assert name in (missing_transcription_key_warning(cfg) or "")

    @pytest.mark.parametrize(
        "service, field", [("assemblyai", "assemblyai_api_key"), ("soniox", "soniox_api_key")]
    )
    def test_present_key_passes(self, service, field):
        cfg = {
            "transcription_service": service,
            "summarization_service": "ollama",
            field: "anything",
        }
        assert api_key_error(cfg) is None
        assert missing_transcription_key_warning(cfg) is None

    def test_warning_only_for_these_services(self):
        assert missing_transcription_key_warning({"transcription_service": "gemini"}) is None
