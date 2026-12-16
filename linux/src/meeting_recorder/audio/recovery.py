"""
Startup recovery of recordings the daemon never finished.

A recording leaves a ``.recording`` lock in its meeting folder until its
segments are joined (see ``audio/recorder.py``). If the daemon died first
(crash, power loss, killed at logout), the folder still has the lock and its
segments, and the Library hides it. At startup the daemon joins those segments
into ``recording.mp3`` and removes the lock, so the meeting reappears and can be
processed from the Library (the Linux counterpart of Android's
``recoverOrphanedRecordings``).

Blocking (runs ffmpeg), so the daemon calls it on its TaskRunner. Locks newer
than ``started_before`` belong to a recording started since, and are skipped.
"""

from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .mixer import build_concat_command, concat_list_text
from .recorder import LOCK_NAME, segment_files

logger = logging.getLogger(__name__)

AUDIO_NAME = "recording.mp3"


def recover_interrupted(
    output_folder: str,
    started_before: float,
    run: Callable[..., Any] = subprocess.run,
) -> list[Path]:
    """Finish every interrupted recording under *output_folder*.

    Returns the meeting folders that were recovered.
    """
    root = Path(os.path.expanduser(output_folder))
    try:
        folders = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return []

    recovered = []
    for folder in sorted(folders):
        lock = folder / LOCK_NAME
        try:
            if lock.stat().st_mtime >= started_before:
                continue  # a recording started after this daemon did
        except OSError:
            continue  # no lock: nothing to recover
        if recover_folder(folder, run):
            recovered.append(folder)
    return recovered


def recover_folder(folder: Path, run: Callable[..., Any] = subprocess.run) -> bool:
    """Join *folder*'s segments into its recording and remove the lock.

    Returns False, leaving the folder untouched, when it has no Linux recording
    (e.g. an Android recording in progress in a synced folder).
    """
    output = folder / AUDIO_NAME
    segments = segment_files(output)
    if not segments and not output.exists():
        return False

    recorded = [s for s in segments if s.stat().st_size > 0]
    for empty in set(segments) - set(recorded):
        empty.unlink(missing_ok=True)

    if len(recorded) == 1:
        recorded[0].replace(output)
    elif recorded and not _join(recorded, output, run):
        # Leave the segments for the user; the Library shows the folder again.
        logger.error("Could not join the segments in %s; they were kept", folder)

    (folder / f"{output.stem}_concat.txt").unlink(missing_ok=True)
    (folder / LOCK_NAME).unlink(missing_ok=True)
    logger.info("Recovered interrupted recording in %s", folder)
    return True


def _join(segments: list[Path], output: Path, run: Callable[..., Any]) -> bool:
    list_path = output.parent / f"{output.stem}_concat.txt"
    list_path.write_text(concat_list_text(segments), encoding="utf-8")
    try:
        result = run(build_concat_command(list_path, output), capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.error("ffmpeg join failed: %s", exc)
        return False
    if result.returncode != 0:
        logger.error("ffmpeg join failed: %s", result.stderr)
        return False
    for seg in segments:
        seg.unlink(missing_ok=True)
    return True
