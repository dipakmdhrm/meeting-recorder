"""
Defines the TranscriptionProvider protocol and a factory function to instantiate configured
transcription services. This provides a consistent interface for converting audio recordings into
text using different AI providers.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from ..config.defaults import (
    DEFAULT_ASSEMBLYAI_MODEL,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_GEMINI_THINKING_LEVEL,
)
from .usage import OnUsage


@runtime_checkable
class TranscriptionProvider(Protocol):
    def transcribe(
        self,
        audio_path: Path,
        on_status: Callable[[str], None] | None = None,
    ) -> str:
        """Transcribe audio file. Returns transcript text."""
        ...


def create_transcription_provider(
    config: dict[str, Any], on_usage: OnUsage | None = None
) -> TranscriptionProvider:
    """Factory: return the configured transcription provider.

    ``on_usage`` receives one usage record per successful API call.
    """
    service = config.get("transcription_service", "gemini")

    if service == "gemini":
        from .providers.gemini import GeminiProvider

        return GeminiProvider(
            api_key=config["gemini_api_key"],
            model=config.get("gemini_transcription_model", DEFAULT_GEMINI_MODEL),
            transcription_prompt=config.get("transcription_prompt", ""),
            timeout_minutes=config.get("llm_request_timeout_minutes", 3),
            thinking_level=config.get(
                "gemini_transcription_thinking_level", DEFAULT_GEMINI_THINKING_LEVEL
            ),
            on_usage=on_usage,
        )

    if service == "elevenlabs":
        from .providers.elevenlabs import ElevenLabsProvider

        return ElevenLabsProvider(
            api_key=config["elevenlabs_api_key"],
            timeout_minutes=config.get("llm_request_timeout_minutes", 5),
            on_usage=on_usage,
        )

    if service == "assemblyai":
        from .providers.assemblyai import AssemblyAIProvider

        return AssemblyAIProvider(
            api_key=config["assemblyai_api_key"],
            model=config.get("assemblyai_model", DEFAULT_ASSEMBLYAI_MODEL),
            timeout_minutes=config.get("llm_request_timeout_minutes", 5),
            on_usage=on_usage,
        )

    if service == "soniox":
        from .providers.soniox import SonioxProvider

        return SonioxProvider(
            api_key=config["soniox_api_key"],
            timeout_minutes=config.get("llm_request_timeout_minutes", 5),
            on_usage=on_usage,
        )

    if service == "whisper":
        from .providers.whisper import WhisperProvider

        return WhisperProvider(
            model=config.get("whisper_model", "large-v3-turbo"),
            on_usage=on_usage,
        )

    if service == "whisper_cpp":
        from .providers.whisper_cpp import WhisperCppProvider

        return WhisperCppProvider(
            model=config.get("whisper_cpp_model", "large-v3-turbo"),
            on_usage=on_usage,
        )

    raise ValueError(f"Unknown transcription service: {service!r}")
