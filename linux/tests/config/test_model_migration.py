"""Tests for migrating stored Gemini model ids to the current lineup."""

import json

import pytest

from meeting_recorder.config import settings
from meeting_recorder.config.defaults import (
    DEFAULT_CONFIG,
    DEFAULT_GEMINI_MODEL,
    GEMINI_MODEL_MIGRATIONS,
    GEMINI_MODELS,
)
from meeting_recorder.config.settings import migrate_gemini_model


@pytest.fixture
def config_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "_config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(settings, "_config_dir", lambda: tmp_path)
    return tmp_path / "config.json"


class TestMigrateGeminiModel:
    @pytest.mark.parametrize("model", GEMINI_MODELS)
    def test_listed_models_pass_through(self, model):
        assert migrate_gemini_model(model) == model

    @pytest.mark.parametrize("old", ["gemini-pro-latest", "gemini-2.5-pro"])
    def test_pro_models_map_to_3_1_pro_preview(self, old):
        assert migrate_gemini_model(old) == "gemini-3.1-pro-preview"

    @pytest.mark.parametrize(
        "old",
        [
            "gemini-flash-latest",
            "gemini-flash-lite-latest",
            "gemini-3-flash-preview",
            "gemini-3.1-flash-lite-preview",
            "gemini-2.5-flash",
            "gemini-2.5-flash-lite",
        ],
    )
    def test_flash_models_map_to_default(self, old):
        assert migrate_gemini_model(old) == DEFAULT_GEMINI_MODEL

    @pytest.mark.parametrize("value", ["gemini-1.5-pro", "not-a-model", "", None, 42])
    def test_unknown_values_fall_back_to_default(self, value):
        assert migrate_gemini_model(value) == DEFAULT_GEMINI_MODEL

    def test_every_migration_target_is_listed(self):
        assert set(GEMINI_MODEL_MIGRATIONS.values()) <= set(GEMINI_MODELS)

    def test_default_is_first_listed_model(self):
        # The settings combos fall back to GEMINI_MODELS[0]; it must be the default.
        assert GEMINI_MODELS[0] == DEFAULT_GEMINI_MODEL
        assert DEFAULT_CONFIG["gemini_transcription_model"] == DEFAULT_GEMINI_MODEL
        assert DEFAULT_CONFIG["gemini_summarization_model"] == DEFAULT_GEMINI_MODEL


class TestLoadMigratesModels:
    def test_old_config_is_migrated_in_memory(self, config_in_tmp):
        stored = {
            "gemini_transcription_model": "gemini-pro-latest",
            "gemini_summarization_model": "gemini-2.5-flash",
        }
        config_in_tmp.write_text(json.dumps(stored))

        cfg = settings.load()

        assert cfg["gemini_transcription_model"] == "gemini-3.1-pro-preview"
        assert cfg["gemini_summarization_model"] == DEFAULT_GEMINI_MODEL
        # Loading never rewrites the file; the migrated ids land on the next save.
        assert json.loads(config_in_tmp.read_text()) == stored

    def test_legacy_single_model_key_is_migrated(self, config_in_tmp):
        config_in_tmp.write_text(json.dumps({"gemini_model": "gemini-flash-latest"}))

        cfg = settings.load()

        assert cfg["gemini_transcription_model"] == DEFAULT_GEMINI_MODEL
        assert cfg["gemini_summarization_model"] == DEFAULT_GEMINI_MODEL

    def test_current_models_are_kept(self, config_in_tmp):
        stored = {
            "gemini_transcription_model": "gemini-4-carbon",
            "gemini_summarization_model": "gemini-4-neon",
        }
        config_in_tmp.write_text(json.dumps(stored))

        cfg = settings.load()

        assert cfg["gemini_transcription_model"] == "gemini-4-carbon"
        assert cfg["gemini_summarization_model"] == "gemini-4-neon"

    def test_clean_install_gets_default(self, config_in_tmp):
        cfg = settings.load()

        assert cfg["gemini_transcription_model"] == DEFAULT_GEMINI_MODEL
        assert cfg["gemini_summarization_model"] == DEFAULT_GEMINI_MODEL


class TestAssemblyAIModel:
    def test_clean_install_gets_stt_3_7(self, config_in_tmp):
        assert settings.load()["assemblyai_model"] == "assemblyai-stt-3-7"

    def test_listed_model_is_kept(self, config_in_tmp):
        config_in_tmp.write_text(json.dumps({"assemblyai_model": "universal-2"}))
        assert settings.load()["assemblyai_model"] == "universal-2"

    @pytest.mark.parametrize("value", ["nano", "", None, 3])
    def test_unknown_model_falls_back(self, config_in_tmp, value):
        config_in_tmp.write_text(json.dumps({"assemblyai_model": value}))
        assert settings.load()["assemblyai_model"] == "assemblyai-stt-3-7"
