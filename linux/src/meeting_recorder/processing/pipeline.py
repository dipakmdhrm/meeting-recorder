"""
Manages the end-to-end AI processing workflow for recorded meetings. It coordinates the execution
of transcription followed by summarization, ensuring that results are correctly saved to the
designated output paths on disk.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..core.task_runner import CancelToken
from .usage import UsageRecord, append_usage, with_stage

logger = logging.getLogger(__name__)


class PipelineCancelled(Exception):
    """Raised when the job's CancelToken is set between pipeline stages."""


class Pipeline:
    """
    Runs the full AI processing pipeline for a completed recording.
    Runs transcription then summarization as separate calls, writing results to disk.
    """

    def __init__(
        self,
        config: dict[str, Any],
        audio_path: Path | None,
        transcript_path: Path | None,
        notes_path: Path | None,
        on_status: Callable[[str], None] | None = None,
    ) -> None:
        self._config = config
        self._audio_path = audio_path
        self._transcript_path = transcript_path
        self._notes_path = notes_path
        self._on_status = on_status
        # Usage of every successful AI call this run made, also appended to the
        # meeting folder's usage.json as each call completes (so a later failure
        # still leaves the cost of the calls that did happen on record).
        self.usage_records: list[UsageRecord] = []

    def run(self, cancel_token: CancelToken | None = None) -> None:
        """Execute the pipeline. Raises on failure, PipelineCancelled on cancel.

        Cancellation is cooperative: the token is checked between stages
        (an in-flight network call still completes, but no further stage
        starts and no results are written).
        """
        # A previous optimisation ran both transcription and summarisation in a single
        # Gemini call (GEMINI_DUAL_PROMPT). It was removed because the model would stop
        # transcribing early (finish_reason=STOP, not MAX_TOKENS) to conserve output
        # budget for the notes section. Separate calls give each task its full quota.
        self._run_separate(cancel_token)

    # ------------------------------------------------------------------

    @staticmethod
    def _check_cancelled(cancel_token: CancelToken | None) -> None:
        if cancel_token is not None and cancel_token.cancelled:
            raise PipelineCancelled()

    def _meeting_dir(self) -> Path | None:
        for path in (self._transcript_path, self._notes_path, self._audio_path):
            if path is not None:
                return path.parent
        return None

    def _record_usage(self, record: UsageRecord) -> None:
        self.usage_records.append(record)
        meeting_dir = self._meeting_dir()
        if meeting_dir is not None:
            append_usage(meeting_dir, record)

    def _maybe_unload(self, provider: object, label: str) -> None:
        """Free the provider's model from GPU/CPU memory if it supports it."""
        unload = getattr(provider, "unload", None)
        if callable(unload):
            if self._on_status:
                self._on_status(f"Freeing GPU memory (unloading {label} model)…")
            unload()

    def _run_separate(self, cancel_token: CancelToken | None = None) -> None:
        """Separate transcription and summarization calls."""
        from .providers.ollama import unload_all_models
        from .summarization import create_summarization_provider
        from .transcription import create_transcription_provider

        # Fail fast with a clear message instead of a confusing error deep
        # inside a provider (e.g. the Gemini upload opening a None path).
        audio_path = self._audio_path
        if audio_path is None:
            raise ValueError("Pipeline requires an audio path to transcribe")

        self._check_cancelled(cancel_token)

        ts_service = self._config.get("transcription_service", "gemini")
        ollama_host = self._config.get("ollama_host", "http://localhost:11434")

        # Before GPU transcription, evict any ollama models that are occupying VRAM.
        if ts_service in ("whisper", "whisper_cpp"):
            loaded = []
            try:
                from .providers.ollama import get_loaded_models

                loaded = get_loaded_models(ollama_host)
            except Exception:
                pass
            if loaded:
                if self._on_status:
                    self._on_status("Freeing GPU memory (unloading ollama models)…")
                unload_all_models(ollama_host)

        # Transcription
        ts_provider = create_transcription_provider(self._config, on_usage=self._record_usage)
        transcript = ts_provider.transcribe(
            audio_path=audio_path,
            on_status=self._on_status,
        )

        # Free transcription model from memory before loading summarization model.
        self._maybe_unload(ts_provider, "transcription")

        self._check_cancelled(cancel_token)

        # Services that only number speakers get names from a summarization-model pass.
        if getattr(ts_provider, "needs_speaker_names", False):
            transcript = self._name_speakers(transcript)
            self._check_cancelled(cancel_token)

        # Summarization
        ss_provider = create_summarization_provider(self._config, on_usage=self._record_usage)
        notes = ss_provider.summarize(transcript, on_status=self._on_status)

        # Free summarization model from memory once done.
        self._maybe_unload(ss_provider, "summarization")

        self._check_cancelled(cancel_token)

        self._write_results(transcript, notes)

        if self._config.get("auto_title", True):
            self._auto_title(notes)

    @property
    def output_paths(self) -> tuple[Path | None, Path | None, Path | None]:
        """Return (audio_path, transcript_path, notes_path) after run() completes."""
        return self._audio_path, self._transcript_path, self._notes_path

    def _name_speakers(self, transcript: str) -> str:
        """Replace ``Person N`` labels with names found by the summarization model.

        Best effort: any failure or unusable reply leaves the labels as they are.
        """
        from .speaker_names import (
            SPEAKER_NAMES_PROMPT,
            apply_names,
            parse_name_mapping,
            person_labels,
        )
        from .summarization import create_summarization_provider

        labels = person_labels(transcript)
        if not labels:
            return transcript
        if self._on_status:
            self._on_status("Identifying speakers…")
        try:
            provider = create_summarization_provider(
                {**self._config, "summarization_prompt": SPEAKER_NAMES_PROMPT},
                on_usage=with_stage(self._record_usage, "speaker_names"),
            )
            reply = provider.summarize(transcript)
        except Exception as exc:
            logger.warning("Speaker naming failed; keeping Person labels: %s", exc)
            return transcript
        return apply_names(transcript, parse_name_mapping(reply, labels))

    def _auto_title(self, notes: str) -> None:
        """Generate a title from the notes and rename the meeting directory."""
        if not self._notes_path or not self._audio_path:
            return

        meeting_dir = self._audio_path.parent
        import re

        if not re.match(r"^\d{4}-\d{2}-\d{2}_\d{2}-\d{2}(?:_\d+)?$", meeting_dir.name):
            # User likely provided a title already
            return

        if self._on_status:
            self._on_status("Generating title…")

        try:
            from datetime import datetime

            from ..config.defaults import TITLE_PROMPT
            from ..utils.meeting_scanner import rename_meeting_path, write_metadata
            from .summarization import create_summarization_provider

            provider = create_summarization_provider(
                {
                    **self._config,
                    "summarization_prompt": self._config.get("title_prompt") or TITLE_PROMPT,
                },
                on_usage=with_stage(self._record_usage, "title"),
            )
            title = provider.summarize(notes)
            title = title.strip().strip('"').strip("'").strip()

            if not title:
                return

            write_metadata(
                meeting_dir,
                {
                    "title": title,
                    "generated_at": datetime.now().isoformat(),
                },
            )

            new_path = rename_meeting_path(meeting_dir, title)
            logger.info("Auto-titled meeting: %s -> %s", meeting_dir.name, new_path.name)

            self._audio_path = new_path / self._audio_path.name
            if self._transcript_path:
                self._transcript_path = new_path / self._transcript_path.name
            if self._notes_path:
                self._notes_path = new_path / self._notes_path.name

        except Exception as exc:
            logger.warning("Auto-title failed: %s", exc)

    def _write_results(self, transcript: str, notes: str) -> None:
        if self._on_status:
            self._on_status("Saving results…")

        if self._transcript_path:
            self._transcript_path.parent.mkdir(parents=True, exist_ok=True)
            self._transcript_path.write_text(transcript, encoding="utf-8")
            logger.info("Transcript saved: %s", self._transcript_path)

        if self._notes_path:
            self._notes_path.parent.mkdir(parents=True, exist_ok=True)
            self._notes_path.write_text(notes, encoding="utf-8")
            logger.info("Notes saved: %s", self._notes_path)
