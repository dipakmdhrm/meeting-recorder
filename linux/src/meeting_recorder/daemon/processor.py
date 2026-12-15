"""
One-shot AI-processing child process, and the daemon-side launcher for it.

Running the pipeline *inside* the daemon would permanently balloon the daemon:
importing the Gemini SDK (`google.genai`) alone costs ~70 MB RSS, and Python
never unloads a module once imported. So — exactly like the GTK window — each
job runs in a short-lived **child process** (`--process`) that loads the heavy
stack, does one job, writes transcript.md/notes.md, and exits, returning the
daemon to its ~40 MB idle footprint.

Protocol (child → daemon, one line each on stdout):
  ``STATUS:<text>``  progress for the job row
  ``USAGE:<json>``   totals of the job's AI usage (sent before RESULT/ERROR;
                     optional, older daemons ignore it)
  ``RESULT:<json>``  final ``[audio, transcript, notes]`` paths (auto-title may
                     have moved them); success
  ``ERROR:<text>``   failure
Anything else on stdout is ignored. Cancellation = the daemon kills the child.

``--process --title <meeting dir>`` is the Library's AI-title button: the window
spawns it directly, it titles and renames one existing meeting, and replies
``RESULT:{"path": ..., "title": ...}`` or ``ERROR:``. It keeps the Gemini SDK out
of the window process just as the job mode keeps it out of the daemon.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

from ..core.run_mode import PROCESS_FLAG, TITLE_FLAG
from .child_io import ChildHandle, emit, failure_message, spawn_child

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Child side (runs in the spawned `--process` process)
# ---------------------------------------------------------------------------


def _emit_usage(records: list) -> None:
    """Send the job's usage totals to the daemon, if any calls were recorded."""
    from ..processing.usage import summarize_usage

    totals = summarize_usage(records)
    if totals is not None:
        emit("USAGE", json.dumps(totals.to_dict()))


def run_processor_child(argv: list[str]) -> int:
    """Entry for ``meeting-recorder --process <audio> <transcript> <notes>``."""
    from ..config import settings
    from ..processing.pipeline import Pipeline
    from ..utils.logging_setup import setup_logging

    setup_logging(role="process")
    if TITLE_FLAG in argv:
        return _run_title(argv)
    try:
        i = argv.index(PROCESS_FLAG)
        audio, transcript, notes = argv[i + 1 : i + 4]
    except (ValueError, IndexError):
        emit("ERROR", "processor: missing audio/transcript/notes arguments")
        return 2

    cfg = settings.load()
    pipeline = Pipeline(
        config=cfg,
        audio_path=Path(audio),
        transcript_path=Path(transcript),
        notes_path=Path(notes),
        on_status=lambda msg: emit("STATUS", msg),
    )
    try:
        pipeline.run()
    except Exception as exc:  # noqa: BLE001 — report any failure to the daemon
        logger.exception("Processor job failed")
        # Calls that succeeded before the failure were still billed.
        _emit_usage(pipeline.usage_records)
        emit("ERROR", str(exc))
        return 1

    _emit_usage(pipeline.usage_records)

    a, t, n = pipeline.output_paths
    emit(
        "RESULT", json.dumps([str(a) if a else None, str(t) if t else None, str(n) if n else None])
    )
    return 0


def _run_title(argv: list[str]) -> int:
    """``--process --title <meeting dir>``: AI-title an existing meeting.

    Replies ``RESULT:{"path": <renamed dir>, "title": <title>}`` or ``ERROR:``.
    """
    from ..config import settings
    from ..processing.title import apply_title, generate_title, summarization_key_error
    from ..processing.usage import append_usage, with_stage

    try:
        meeting_dir = Path(argv[argv.index(TITLE_FLAG) + 1])
    except IndexError:
        emit("ERROR", "processor: missing meeting folder argument")
        return 2
    try:
        notes_path = meeting_dir / "notes.md"
        if not notes_path.exists():
            raise RuntimeError("notes.md not found")
        cfg = settings.load()
        key_error = summarization_key_error(cfg)
        if key_error:
            raise RuntimeError(key_error)
        # Usage is appended to the folder before it is renamed.
        on_usage = with_stage(lambda record: append_usage(meeting_dir, record), "title")
        title = generate_title(cfg, notes_path.read_text(encoding="utf-8"), on_usage)
        if not title:
            raise RuntimeError("LLM returned empty title")
        new_path = apply_title(meeting_dir, title)
    except Exception as exc:  # noqa: BLE001 — report any failure to the window
        logger.exception("Title generation failed")
        emit("ERROR", str(exc))
        return 1
    emit("RESULT", json.dumps({"path": str(new_path), "title": title}))
    return 0


# ---------------------------------------------------------------------------
# Daemon side (spawns and reads the child on the GLib main loop)
# ---------------------------------------------------------------------------


class ProcessorLauncher:
    """Spawns `--process` children and streams their protocol back as callbacks.

    All callbacks fire on the daemon's GLib main loop, so the engine mutates
    job state on the main thread.
    """

    def launch(
        self,
        audio: str,
        transcript: str,
        notes: str,
        *,
        on_status: Callable[[str], None],
        on_done: Callable[[list], None],
        on_error: Callable[[str], None],
        on_usage: Callable[[dict], None] | None = None,
    ) -> ChildHandle:
        state: dict = {"paths": None, "error": None}

        def on_message(prefix: str, payload: str) -> None:
            if prefix == "STATUS":
                on_status(payload)
            elif prefix == "RESULT":
                try:
                    state["paths"] = json.loads(payload)
                except ValueError:
                    state["error"] = "processor returned malformed result"
            elif prefix == "USAGE":
                try:
                    totals = json.loads(payload)
                except ValueError:
                    return
                if on_usage is not None and isinstance(totals, dict):
                    on_usage(totals)
            elif prefix == "ERROR":
                state["error"] = payload

        def on_exit(stderr_lines: list[str]) -> None:
            if state["error"] is None and state["paths"] is not None:
                on_done(state["paths"])
                return
            message = state["error"] or "processing exited without a result"
            on_error(failure_message(message, stderr_lines, "Processor"))

        return spawn_child(
            [PROCESS_FLAG, audio, transcript, notes], on_message=on_message, on_exit=on_exit
        )
