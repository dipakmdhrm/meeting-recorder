"""
Generate a meeting title from its notes and rename the meeting folder to it.

Shared by the pipeline's auto-title (right after a recording is summarized) and
the Library's AI-title button (``--process --title <meeting dir>``), so both
use the same prompt, clean the model output the same way, and record usage the
same way. Runs only in the processing child, never in the daemon or window.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from ..config.defaults import TITLE_PROMPT
from .usage import OnUsage


def summarization_key_error(config: dict[str, Any]) -> str | None:
    """The missing-key error for the summarization service, if any.

    A title only calls the summarization service, so a missing transcription
    key must not block it (unlike ``settings.api_key_error``).
    """
    uses_gemini = config.get("summarization_service", "gemini") == "gemini"
    if uses_gemini and not config.get("gemini_api_key"):
        return "Gemini API key is not configured. Please open Settings."
    return None


def clean_title(raw: str) -> str:
    """Strip whitespace and surrounding quotes from the model's answer."""
    return raw.strip().strip('"').strip("'").strip()


def generate_title(config: dict[str, Any], notes: str, on_usage: OnUsage | None = None) -> str:
    """Ask the summarization service for a title; "" if it returned nothing."""
    from .summarization import create_summarization_provider

    provider = create_summarization_provider(
        {**config, "summarization_prompt": config.get("title_prompt") or TITLE_PROMPT},
        on_usage=on_usage,
    )
    return clean_title(provider.summarize(notes))


def apply_title(meeting_dir: Path, title: str) -> Path:
    """Record the title in meeting.json, rename the folder, return its new path."""
    from ..utils.meeting_scanner import rename_meeting_path, write_metadata

    # meeting.json is written before the rename, while the old path is valid.
    write_metadata(meeting_dir, {"title": title, "generated_at": datetime.now().isoformat()})
    return rename_meeting_path(meeting_dir, title)
