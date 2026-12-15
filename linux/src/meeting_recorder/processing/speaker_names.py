"""
Speaker-name pass for transcription services that only number speakers
(AssemblyAI, Soniox).

The transcript, with ``Person N`` speaker labels, is sent to the configured
summarization model with ``SPEAKER_NAMES_PROMPT``; the reply is parsed into a
label -> name mapping and applied to the speaker markers. Everything here is
pure, so the pass is fully unit-testable; the pipeline does the model call.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping

# Speaker markers as written by providers/diarized.py:format_turns.
_MARKER = re.compile(r"\*\*(Person \d+):\*\*")
_PLACEHOLDER_NAME = re.compile(r"^(person|speaker)\s*\d+$", re.IGNORECASE)
_MAX_NAME_LENGTH = 60

# Filled with str.format(transcript=...), so literal braces are doubled.
SPEAKER_NAMES_PROMPT = """\
The meeting transcript below labels its speakers Person 1, Person 2, and so on.

For each label, find that speaker's name from the conversation itself, for example \
when they introduce themselves or someone addresses them by name. Do not guess: if \
the conversation does not make a speaker's name clear, use null.

Reply with only a JSON object mapping every label to a name or null, like:
{{"Person 1": "Alice", "Person 2": null}}

TRANSCRIPT:
{transcript}
"""


def person_labels(transcript: str) -> list[str]:
    """The distinct ``Person N`` speaker labels, in order of first appearance."""
    labels: list[str] = []
    for match in _MARKER.finditer(transcript):
        if match.group(1) not in labels:
            labels.append(match.group(1))
    return labels


def parse_name_mapping(reply: str, labels: Iterable[str]) -> dict[str, str]:
    """Parse the model's reply into ``{label: name}`` for the given labels. Pure.

    Tolerates prose or code fences around the JSON object. Keeps only known
    labels with a usable name: a non-empty string, not too long, not itself a
    placeholder such as "Person 2", and not given to more than one label (an
    ambiguous name is dropped for every label that got it).
    """
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        data = json.loads(reply[start : end + 1])
    except ValueError:
        return {}
    if not isinstance(data, Mapping):
        return {}

    mapping: dict[str, str] = {}
    for label in labels:
        name = data.get(label)
        if not isinstance(name, str):
            continue
        name = " ".join(name.split())
        if not name or len(name) > _MAX_NAME_LENGTH or "*" in name:
            continue
        if _PLACEHOLDER_NAME.match(name):
            continue
        mapping[label] = name

    counts: dict[str, int] = {}
    for name in mapping.values():
        counts[name.casefold()] = counts.get(name.casefold(), 0) + 1
    return {label: name for label, name in mapping.items() if counts[name.casefold()] == 1}


def apply_names(transcript: str, mapping: Mapping[str, str]) -> str:
    """Replace ``**Person N:**`` speaker markers with names from ``mapping``. Pure.

    Only the speaker markers change; a label without a name stays as it is, and
    mentions of "Person 1" inside the spoken text are left alone.
    """
    return _MARKER.sub(lambda m: f"**{mapping.get(m.group(1), m.group(1))}:**", transcript)
