"""
Manages persistent application configuration. It provides functions to load and save user settings
from a JSON file, ensuring that sensitive data like API keys are stored with restricted file
permissions and merged with default values.
"""

from __future__ import annotations

import json
import logging
import os
import stat
from pathlib import Path
from typing import Any

from .defaults import (
    ASSEMBLYAI_MODELS,
    CONFIG_DIR,
    CONFIG_FILE,
    DEFAULT_ASSEMBLYAI_MODEL,
    DEFAULT_CONFIG,
    DEFAULT_GEMINI_MODEL,
    GEMINI_MODEL_MIGRATIONS,
    GEMINI_MODELS,
)
from .keyring_store import KeyringStore

logger = logging.getLogger(__name__)

# Written to config.json in place of the real key when it lives in the
# Secret Service keyring. Deliberately not a plausible key value.
KEYRING_SENTINEL = "@keyring"

# Secret config fields kept in the keyring, mapped to the keyring purpose and
# label of their entry. ``None`` means the store's defaults (the Gemini key's
# original attributes, so keys stored by earlier versions keep resolving).
_SECRET_FIELDS: dict[str, tuple[str, str] | None] = {
    "gemini_api_key": None,
    "elevenlabs_api_key": ("elevenlabs-api-key", "Meeting Recorder - ElevenLabs API key"),
    "assemblyai_api_key": ("assemblyai-api-key", "Meeting Recorder - AssemblyAI API key"),
    "soniox_api_key": ("soniox-api-key", "Meeting Recorder - Soniox API key"),
}
_SECRET_NAMES = {
    "gemini_api_key": "Gemini",
    "elevenlabs_api_key": "ElevenLabs",
    "assemblyai_api_key": "AssemblyAI",
    "soniox_api_key": "Soniox",
}

# Transcription services that need their own API key, mapped to its config field.
_TRANSCRIPTION_KEY_FIELDS = {
    "elevenlabs": "elevenlabs_api_key",
    "assemblyai": "assemblyai_api_key",
    "soniox": "soniox_api_key",
}

_keyring_store: KeyringStore | None = None


def _get_keyring() -> KeyringStore:
    global _keyring_store
    if _keyring_store is None:
        _keyring_store = KeyringStore()
    return _keyring_store


def _store_for(field: str, keyring: KeyringStore | None) -> KeyringStore:
    """The keyring store for secret ``field``, derived from ``keyring`` when given.

    Every secret shares one Secret Service backend; an injected store (tests)
    therefore isolates all secrets, never only the Gemini one.
    """
    base = keyring or _get_keyring()
    purpose = _SECRET_FIELDS[field]
    if purpose is None:
        return base
    return base.for_purpose(*purpose)


def _config_path() -> Path:
    return Path(os.path.expanduser(CONFIG_FILE))


def _config_dir() -> Path:
    return Path(os.path.expanduser(CONFIG_DIR))


def migrate_gemini_model(model_id: object) -> str:
    """Return a model id from the current lineup for a stored ``model_id``.

    Pure. A listed id passes through; an id from an earlier version maps to its
    replacement; anything else (unknown, empty, wrong type) gets the default.
    """
    if not isinstance(model_id, str):
        return DEFAULT_GEMINI_MODEL
    if model_id in GEMINI_MODELS:
        return model_id
    return GEMINI_MODEL_MIGRATIONS.get(model_id, DEFAULT_GEMINI_MODEL)


def load(keyring: KeyringStore | None = None) -> dict[str, Any]:
    """Load config, returning defaults merged with stored values.

    A ``@keyring`` sentinel in an API-key field is resolved from the Secret
    Service; if the keyring is unreachable the key comes back empty (the UI
    then prompts for it) rather than crashing.
    """
    path = _config_path()
    config = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            with open(path) as f:
                stored = json.load(f)

            # Migration: if old gemini_model exists, copy it to the new keys
            if "gemini_model" in stored:
                stored.setdefault("gemini_transcription_model", stored["gemini_model"])
                stored.setdefault("gemini_summarization_model", stored["gemini_model"])

            # Merge: stored values override defaults, unknown keys ignored
            for key in DEFAULT_CONFIG:
                if key in stored:
                    config[key] = stored[key]
        except Exception as exc:
            logger.warning("Failed to load config: %s", exc)

    # Models removed from the lineup map to their replacement. In memory only:
    # the migrated id reaches disk on the next save, so loading never writes.
    for key in ("gemini_transcription_model", "gemini_summarization_model"):
        config[key] = migrate_gemini_model(config.get(key))
    if config.get("assemblyai_model") not in ASSEMBLYAI_MODELS:
        config["assemblyai_model"] = DEFAULT_ASSEMBLYAI_MODEL

    for field in _SECRET_FIELDS:
        if config.get(field) != KEYRING_SENTINEL:
            continue
        config[field] = _store_for(field, keyring).get() or ""
    return config


def save(config: dict[str, Any], keyring: KeyringStore | None = None) -> None:
    """Save config with 600 permissions; API keys go to the keyring when possible.

    When the Secret Service is available each real key is stored there and
    config.json only carries the ``@keyring`` sentinel; otherwise the key is
    written to the chmod-600 file as before.
    """
    to_write = dict(config)
    for field in _SECRET_FIELDS:
        _save_secret(to_write, field, _store_for(field, keyring))
    _write(to_write)


def _save_secret(to_write: dict[str, Any], field: str, store: KeyringStore) -> None:
    """Move secret ``field`` of ``to_write`` into ``store``, leaving the sentinel."""
    key = str(to_write.get(field) or "")
    if key and key != KEYRING_SENTINEL:
        if store.available() and store.set(key):
            to_write[field] = KEYRING_SENTINEL
        return
    if key:
        return
    if store.available():
        # Key cleared — don't leave a stale secret behind in the keyring.
        store.delete()
    elif _stored_key_is_sentinel(field):
        # The keyring is unreachable (e.g. locked and the unlock prompt
        # was dismissed), so this empty key almost certainly came from a
        # failed load(), not from the user clearing it. Keep the sentinel
        # so the secret is not silently lost by saving unrelated settings.
        to_write[field] = KEYRING_SENTINEL


def _stored_key_is_sentinel(field: str) -> bool:
    """True if config.json on disk currently stores the keyring sentinel in ``field``."""
    try:
        stored = json.loads(_config_path().read_text())
    except Exception:
        return False
    return isinstance(stored, dict) and stored.get(field) == KEYRING_SENTINEL


def migrate_key_to_keyring(keyring: KeyringStore | None = None) -> bool:
    """One-time startup migration: move plaintext API keys into the keyring.

    Returns True if any key was moved. No-op (False) when there is no plaintext
    key, or the keyring is unavailable — plaintext chmod-600 storage then
    remains in effect.
    """
    path = _config_path()
    if not path.exists():
        return False
    try:
        stored = json.loads(path.read_text())
    except Exception:
        return False
    moved = False
    for field in _SECRET_FIELDS:
        key = str(stored.get(field) or "")
        if not key or key == KEYRING_SENTINEL:
            continue
        store = _store_for(field, keyring)
        if not (store.available() and store.set(key)):
            continue
        stored[field] = KEYRING_SENTINEL
        moved = True
        logger.info(
            "Migrated %s API key from config.json into the Secret Service keyring",
            _SECRET_NAMES[field],
        )
    if moved:
        _write(stored)
    return moved


def _write(config: dict[str, Any]) -> None:
    """Atomically write config.json with 600 permissions."""
    d = _config_dir()
    d.mkdir(parents=True, exist_ok=True)

    path = _config_path()
    # Write to a temp file first so a crash or disk-full error never leaves a
    # half-written (and therefore unparseable) config.json.
    tmp = path.with_suffix(".tmp")
    try:
        with open(tmp, "w") as f:
            json.dump(config, f, indent=2)
        # Lock down permissions before the rename so there is no window where the
        # file is world-readable. The config may store API keys in plaintext
        # when no keyring is available.
        os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        tmp.rename(path)
        # rename() preserves permissions on Linux, but set them again to be safe
        # (e.g. if the file already existed with looser permissions).
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    except Exception as exc:
        logger.error("Failed to save config: %s", exc)
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        raise


def get(key: str, default: Any = None) -> Any:
    """Convenience: load config and return a single key."""
    return load().get(key, default)


def api_key_error(config: dict[str, Any]) -> str | None:
    """Hard pre-flight check: a cloud service is selected but its key is not set."""
    uses_gemini = "gemini" in (
        config.get("transcription_service", "gemini"),
        config.get("summarization_service", "gemini"),
    )
    if uses_gemini and not config.get("gemini_api_key"):
        return "Gemini API key is not configured. Please open Settings."
    key_field = _TRANSCRIPTION_KEY_FIELDS.get(config.get("transcription_service", ""))
    if key_field and not config.get(key_field):
        return f"{_SECRET_NAMES[key_field]} API key is not configured. Please open Settings."
    return None


def missing_transcription_key_warning(config: dict[str, Any]) -> str | None:
    """Warning for a selected AssemblyAI or Soniox service with no key. Pure.

    Neither provider documents a key format, so unlike Gemini and ElevenLabs
    only a missing key is reported.
    """
    service = config.get("transcription_service")
    if service not in ("assemblyai", "soniox"):
        return None
    key_field = _TRANSCRIPTION_KEY_FIELDS[service]
    if (config.get(key_field) or "").strip():
        return None
    return f"{_SECRET_NAMES[key_field]} is selected for transcription but no API key is set."


def gemini_key_warning(config: dict[str, Any]) -> str | None:
    """Return a human-readable warning if the configured Gemini key looks wrong.

    Pure (unit-testable). Only a *format* check — no network call. Google API
    keys start with "AIza"; a mismatch almost always means a paste error, and
    catching it at save time beats a failed job at the end of a meeting.
    """
    uses_gemini = "gemini" in (
        config.get("transcription_service", "gemini"),
        config.get("summarization_service", "gemini"),
    )
    if not uses_gemini:
        return None
    key = (config.get("gemini_api_key") or "").strip()
    if not key:
        return "Gemini is selected as a service but no API key is set."
    if not key.startswith("AIza") or len(key) < 35:
        return (
            "The Gemini API key does not look like a Google API key "
            '(expected to start with "AIza"). Double-check it in Settings.'
        )
    return None


def elevenlabs_key_warning(config: dict[str, Any]) -> str | None:
    """Return a human-readable warning if the configured ElevenLabs key looks wrong.

    Pure (unit-testable), a *format* check only, like ``gemini_key_warning``.
    ElevenLabs API keys start with "sk_".
    """
    if config.get("transcription_service") != "elevenlabs":
        return None
    key = (config.get("elevenlabs_api_key") or "").strip()
    if not key:
        return "ElevenLabs is selected for transcription but no API key is set."
    if not key.startswith("sk_") or len(key) < 20:
        return (
            "The ElevenLabs API key does not look like an ElevenLabs key "
            '(expected to start with "sk_"). Double-check it in Settings.'
        )
    return None
