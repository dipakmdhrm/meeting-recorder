"""
Per-meeting AI usage: one record per successful API call (tokens, audio length,
estimated cost), stored in ``usage.json`` next to the meeting's transcript.

Stdlib only, so the GTK-free daemon and the Library can import it cheaply.
Costs are estimates at paid-tier list prices: the APIs do not say whether a
key is on a free tier. Each record stores the price it was costed at, so later
price changes never rewrite history.

Reading never raises: old meetings have no usage.json, and a damaged file must
not break the Library.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

USAGE_FILE = "usage.json"
_FORMAT_VERSION = 1

STAGES = ("transcription", "speaker_names", "summarization", "title")


@dataclass(frozen=True)
class Price:
    """List price: USD per 1M tokens, or per hour of audio for audio-billed services."""

    input: float = 0.0
    output: float = 0.0
    cached: float = 0.0
    per_audio_hour: float = 0.0


# Gemini Standard paid-tier list prices (USD per 1M tokens, prompts <= 200k tokens),
# from the Gemini API pricing page, checked 2026-12-15. Thinking tokens bill at the
# output rate. Each model lists (effective_from, price) entries, oldest first.
_GEMINI_PRICES: dict[str, list[tuple[date, Price]]] = {
    "gemini-3.8-flash": [
        (date.min, Price(input=0.75, output=3.75, cached=0.075)),
        (date(2027, 1, 1), Price(input=1.50, output=7.50, cached=0.15)),
    ],
    "gemini-4-carbon": [(date.min, Price(input=4.00, output=20.00, cached=0.20))],
    "gemini-4-neon": [(date.min, Price(input=3.00, output=15.00, cached=0.15))],
    "gemini-4-hydrogen": [(date.min, Price(input=1.50, output=7.50, cached=0.075))],
    "gemini-3.1-pro-preview": [(date.min, Price(input=2.00, output=12.00, cached=0.20))],
}
# Higher rate for prompts over 200k tokens, where the pricing page lists one.
_GEMINI_LONG_PROMPT_PRICES = {
    "gemini-3.1-pro-preview": Price(input=4.00, output=18.00, cached=0.40),
}
_LONG_PROMPT_TOKENS = 200_000

# ElevenLabs Scribe batch transcription: $0.20 per hour of audio, billed per second.
_ELEVENLABS_PRICE = Price(per_audio_hour=0.20)

# AssemblyAI pre-recorded, per hour of audio including the $0.02/h speaker-label
# add-on (pricing page updated 2026-12-11).
_ASSEMBLYAI_PRICES = {
    "assemblyai-stt-3-7": Price(per_audio_hour=0.23),
    "universal-2": Price(per_audio_hour=0.17),
}

# Soniox async transcription: about $0.10 per hour, speaker labels included
# (pricing page, checked 2026-12-15).
_SONIOX_PRICE = Price(per_audio_hour=0.10)

# Services that run on this machine: no API bill.
LOCAL_SERVICES = frozenset({"whisper", "whisper_cpp", "ollama"})

_STAGE_LABELS = {
    "transcription": "Transcription",
    "speaker_names": "Speaker names",
    "summarization": "Notes",
    "title": "Title",
}
_SERVICE_LABELS = {
    "gemini": "Gemini",
    "elevenlabs": "ElevenLabs",
    "assemblyai": "AssemblyAI",
    "soniox": "Soniox",
    "whisper": "Whisper",
    "whisper_cpp": "whisper.cpp",
    "ollama": "Ollama",
}


@dataclass(frozen=True)
class UsageRecord:
    """One successful AI call. Token fields are None when the service has no tokens."""

    time: str
    stage: str
    service: str
    model: str
    model_version: str | None = None
    thinking_level: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    cached_tokens: int | None = None
    audio_seconds: float | None = None
    cost_usd: float | None = None
    price: dict[str, float] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: object) -> UsageRecord | None:
        """Rebuild a record; None if ``data`` is not a usable record."""
        if not isinstance(data, Mapping):
            return None
        time, stage = _as_str(data.get("time")), _as_str(data.get("stage"))
        service, model = _as_str(data.get("service")), _as_str(data.get("model"))
        if not (time and stage and service and model):
            return None
        price = data.get("price")
        return cls(
            time=time,
            stage=stage,
            service=service,
            model=model,
            model_version=_as_str(data.get("model_version")),
            thinking_level=_as_str(data.get("thinking_level")),
            input_tokens=_as_int(data.get("input_tokens")),
            output_tokens=_as_int(data.get("output_tokens")),
            thinking_tokens=_as_int(data.get("thinking_tokens")),
            cached_tokens=_as_int(data.get("cached_tokens")),
            audio_seconds=_as_float(data.get("audio_seconds")),
            cost_usd=_as_float(data.get("cost_usd")),
            price=_as_price_dict(price),
        )


@dataclass(frozen=True)
class UsageTotals:
    """Sum over a meeting's (or a job's) records."""

    cost_usd: float
    calls: int
    unknown_cost_calls: int
    input_tokens: int
    output_tokens: int
    thinking_tokens: int
    audio_seconds: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: object) -> UsageTotals | None:
        if not isinstance(data, Mapping):
            return None
        calls = _as_int(data.get("calls"))
        if not calls:
            return None
        return cls(
            cost_usd=_as_float(data.get("cost_usd")) or 0.0,
            calls=calls,
            unknown_cost_calls=_as_int(data.get("unknown_cost_calls")) or 0,
            input_tokens=_as_int(data.get("input_tokens")) or 0,
            output_tokens=_as_int(data.get("output_tokens")) or 0,
            thinking_tokens=_as_int(data.get("thinking_tokens")) or 0,
            audio_seconds=_as_float(data.get("audio_seconds")) or 0.0,
        )


OnUsage = Callable[[UsageRecord], None]


# ── pricing ───────────────────────────────────────────────────────────────────


def estimate_cost(
    service: str,
    model: str,
    *,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    thinking_tokens: int | None = None,
    cached_tokens: int | None = None,
    audio_seconds: float | None = None,
    on: date | None = None,
) -> tuple[float | None, Price | None]:
    """Estimated USD cost of one call, and the price used. Pure.

    Gemini's input count already includes cached tokens, which bill at the
    cache rate; thinking tokens bill at the output rate. Local services cost
    0. An unknown service or model returns ``(None, None)`` rather than a guess.
    """
    if service in LOCAL_SERVICES:
        return 0.0, Price()
    if service in ("elevenlabs", "assemblyai", "soniox"):
        audio_price = _audio_price(service, model)
        if audio_price is None or audio_seconds is None:
            return None, None
        return audio_seconds / 3600 * audio_price.per_audio_hour, audio_price
    if service != "gemini":
        return None, None

    tokens_in = input_tokens or 0
    price = _gemini_price(model, on or date.today(), tokens_in)
    if price is None:
        return None, None
    cached = min(cached_tokens or 0, tokens_in)
    billed_output = (output_tokens or 0) + (thinking_tokens or 0)
    cost = (
        (tokens_in - cached) * price.input + cached * price.cached + billed_output * price.output
    ) / 1_000_000
    return cost, price


def _audio_price(service: str, model: str) -> Price | None:
    """Per-hour price of an audio-billed transcription service, if known."""
    if service == "elevenlabs":
        return _ELEVENLABS_PRICE
    if service == "soniox":
        return _SONIOX_PRICE
    return _ASSEMBLYAI_PRICES.get(model)


def _gemini_price(model: str, on: date, input_tokens: int) -> Price | None:
    if input_tokens > _LONG_PROMPT_TOKENS and model in _GEMINI_LONG_PROMPT_PRICES:
        return _GEMINI_LONG_PROMPT_PRICES[model]
    entries = _GEMINI_PRICES.get(model)
    if not entries:
        return None
    current = entries[0][1]
    for effective_from, price in entries:
        if on < effective_from:
            break
        current = price
    return current


def new_record(
    stage: str,
    service: str,
    model: str,
    *,
    model_version: str | None = None,
    thinking_level: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    thinking_tokens: int | None = None,
    cached_tokens: int | None = None,
    audio_seconds: float | None = None,
    now: datetime | None = None,
) -> UsageRecord:
    """Build a record stamped with ``now`` and costed at that day's list price.

    The price is looked up by the concrete ``model_version`` when the table
    knows it, else by the configured ``model``.
    """
    when = now or datetime.now()
    priced_model = model_version if model_version in _GEMINI_PRICES else model
    cost, price = estimate_cost(
        service,
        priced_model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        thinking_tokens=thinking_tokens,
        cached_tokens=cached_tokens,
        audio_seconds=audio_seconds,
        on=when.date(),
    )
    return UsageRecord(
        time=when.isoformat(timespec="seconds"),
        stage=stage,
        service=service,
        model=model,
        model_version=model_version,
        thinking_level=thinking_level,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        thinking_tokens=thinking_tokens,
        cached_tokens=cached_tokens,
        audio_seconds=audio_seconds,
        cost_usd=round(cost, 6) if cost is not None else None,
        price=_price_dict(price) if price is not None else None,
    )


def _price_dict(price: Price) -> dict[str, float]:
    return {k: v for k, v in asdict(price).items() if v}


# ── reporting hooks ───────────────────────────────────────────────────────────


def report_usage(on_usage: OnUsage | None, build: Callable[[], UsageRecord | None]) -> None:
    """Build a record and hand it to ``on_usage``. Best effort: never raises.

    Providers call this after each successful response; a failure to build or
    store a record must never fail the transcription or summary itself.
    """
    if on_usage is None:
        return
    try:
        record = build()
        if record is None:
            return
        on_usage(record)
    except Exception:
        logger.warning("Could not record AI usage", exc_info=True)


def with_stage(on_usage: OnUsage | None, stage: str) -> OnUsage | None:
    """Wrap ``on_usage`` so every record is relabelled as ``stage`` (e.g. a title call)."""
    if on_usage is None:
        return None
    return lambda record: on_usage(replace(record, stage=stage))


# ── usage.json ────────────────────────────────────────────────────────────────


def read_usage(meeting_dir: Path) -> list[UsageRecord]:
    """All usable records in ``meeting_dir/usage.json``. Never raises.

    A missing, empty, unreadable or malformed file yields ``[]`` (old meetings
    have none); individual records that don't parse are skipped.
    """
    try:
        data = json.loads((meeting_dir / USAGE_FILE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception as exc:
        logger.debug("Ignoring unreadable %s in %s: %s", USAGE_FILE, meeting_dir, exc)
        return []
    calls = data.get("calls") if isinstance(data, dict) else None
    if not isinstance(calls, list):
        return []
    records = [UsageRecord.from_dict(call) for call in calls]
    return [r for r in records if r is not None]


def append_usage(meeting_dir: Path, record: UsageRecord) -> None:
    """Append ``record`` to ``meeting_dir/usage.json`` atomically. Never raises.

    Entries already in the file are kept as-is, even ones this version can't
    parse. A file that is not valid usage JSON is moved aside to
    ``usage.json.bad`` and a new one started, so a damaged file never blocks
    recording.
    """
    try:
        path = meeting_dir / USAGE_FILE
        calls = _existing_calls_for_append(path)
        calls.append(record.to_dict())
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps({"version": _FORMAT_VERSION, "calls": calls}, indent=2), encoding="utf-8"
        )
        tmp.replace(path)
    except Exception:
        logger.warning("Could not write %s in %s", USAGE_FILE, meeting_dir, exc_info=True)


def _existing_calls_for_append(path: Path) -> list[Any]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = None
    calls = data.get("calls") if isinstance(data, dict) else None
    if isinstance(calls, list):
        return calls
    bad = path.with_name(USAGE_FILE + ".bad")
    path.replace(bad)
    logger.warning("Moved unreadable %s aside to %s", path, bad.name)
    return []


# ── totals and display ────────────────────────────────────────────────────────


def summarize_usage(records: Iterable[UsageRecord]) -> UsageTotals | None:
    """Totals over ``records``; None when there are none (e.g. an old meeting)."""
    items = list(records)
    if not items:
        return None
    return UsageTotals(
        cost_usd=sum(r.cost_usd for r in items if r.cost_usd is not None),
        calls=len(items),
        unknown_cost_calls=sum(1 for r in items if r.cost_usd is None),
        input_tokens=sum(r.input_tokens or 0 for r in items),
        output_tokens=sum(r.output_tokens or 0 for r in items),
        thinking_tokens=sum(r.thinking_tokens or 0 for r in items),
        audio_seconds=sum(r.audio_seconds or 0.0 for r in items),
    )


def format_cost(usd: float | None) -> str:
    """``$0.04 est.``; under a cent shows ``<$0.01 est.``; None is ``cost unknown``."""
    if usd is None:
        return "cost unknown"
    if usd == 0:
        return "$0.00"
    if usd < 0.01:
        return "<$0.01 est."
    return f"${usd:.2f} est."


def totals_cost_text(totals: UsageTotals | None) -> str:
    """Short cost label for a Library row or job row; ``""`` when there is no usage."""
    if totals is None:
        return ""
    if totals.unknown_cost_calls == totals.calls:
        return "cost unknown"
    text = format_cost(totals.cost_usd)
    if totals.unknown_cost_calls:
        text += " + unpriced calls"
    return text


def usage_breakdown_lines(records: Iterable[UsageRecord]) -> list[str]:
    """One human-readable line per call, for the Library's usage popover."""
    return [_breakdown_line(r) for r in records]


def _breakdown_line(record: UsageRecord) -> str:
    try:
        when = datetime.fromisoformat(record.time)
        stamp = f"{when:%d %b} {when:%I:%M %p}".replace(" 0", " ").lstrip("0")
    except ValueError:
        stamp = record.time
    stage = _STAGE_LABELS.get(record.stage, record.stage)
    service = _SERVICE_LABELS.get(record.service, record.service)
    model = record.model_version or record.model
    if record.audio_seconds is not None:
        amount = f"audio {_format_seconds(record.audio_seconds)}"
    elif record.input_tokens is not None or record.output_tokens is not None:
        amount = (
            f"in {record.input_tokens or 0:,} / out {record.output_tokens or 0:,}"
            f" / thinking {record.thinking_tokens or 0:,}"
        )
    else:
        amount = "local"
    return f"{stamp}  {stage}  {service} {model}  {amount}  {format_cost(record.cost_usd)}"


def _format_seconds(seconds: float) -> str:
    total = int(round(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m {secs}s"


# ── tolerant field coercion ───────────────────────────────────────────────────


def _as_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _as_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _as_price_dict(value: object) -> dict[str, float] | None:
    if not isinstance(value, Mapping):
        return None
    return {str(k): float(v) for k, v in value.items() if _as_float(v) is not None}
