"""
Shared transcript formatting for the speaker-labelling cloud services
(ElevenLabs Scribe, AssemblyAI, Soniox).

Each provider converts its own response into ``Turn`` items; ``format_turns``
renders them as the ``[HH:MM:SS] **Name:** text`` lines the Gemini prompt
produces, so transcript.md looks the same whichever service wrote it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Turn:
    """A stretch of speech. ``speaker`` is the provider's label, or None if unknown."""

    start_seconds: float
    speaker: str | None
    text: str


def timestamp(seconds: float) -> str:
    """``HH:MM:SS`` for a time in seconds."""
    total = int(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def format_turns(turns: Iterable[Turn], names: Mapping[str, str] | None = None) -> str:
    """Render turns as ``[HH:MM:SS] **Label:** text`` lines. Pure.

    Consecutive turns with the same label merge into one, stamped with the first
    one's start. A speaker the provider named (``names[speaker]``) keeps that
    name; other speakers become ``Person 1``, ``Person 2``... in order of first
    appearance. A turn without a speaker joins the current turn, or is labelled
    ``Unknown`` when it comes first. Empty text is skipped.
    """
    names = names or {}
    labels: dict[str, str] = {}
    merged: list[tuple[str, float, list[str]]] = []

    def label_for(speaker: str) -> str:
        if speaker not in labels:
            name = names.get(speaker)
            unnamed = sum(1 for s in labels if not names.get(s))
            labels[speaker] = name if name else f"Person {unnamed + 1}"
        return labels[speaker]

    for turn in turns:
        text = turn.text.strip()
        if not text:
            continue
        if turn.speaker is None and merged:
            merged[-1][2].append(text)
            continue
        label = label_for(turn.speaker) if turn.speaker is not None else "Unknown"
        if merged and merged[-1][0] == label:
            merged[-1][2].append(text)
            continue
        merged.append((label, turn.start_seconds, [text]))

    return "\n".join(
        f"[{timestamp(start)}] **{label}:** {' '.join(texts)}" for label, start, texts in merged
    )
