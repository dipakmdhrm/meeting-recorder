"""
Records one meeting with ffmpeg reading PulseAudio/PipeWire sources.

Pause/resume works via segments: pause stops the current ffmpeg (which finalizes
its segment file) and resume starts a new one, so paused time is left out of the
recording. ``stop()`` joins the segments into the final file.

Everything runs on the GLib main loop. ffmpeg runs under ``Gio.Subprocess`` and
its exit (with the captured stderr) arrives as one main-loop callback, so the
recorder needs no threads or locks, and its callbacks are already on the main
thread. The process spawner is injected, so the segment and join logic is
unit-tested without ffmpeg or a main loop.

While recording, a ``.recording`` lock file sits in the meeting folder: the
Library skips the folder, and the daemon's startup recovery
(``audio/recovery.py``) joins the segments of a recording that was never
finished.
"""

from __future__ import annotations

import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from .devices import get_default_sink, get_default_source, get_monitor_source
from .mixer import (
    build_concat_command,
    build_ffmpeg_command,
    build_ffmpeg_command_mic_only,
    concat_list_text,
)

logger = logging.getLogger(__name__)

LOCK_NAME = ".recording"

# How long a terminated ffmpeg gets to finalize its file before it is killed.
_TERMINATE_GRACE_S = 10
_STDERR_LINES = 20


class RecordingError(Exception):
    pass


class ProcessHandle(Protocol):
    def terminate(self) -> None: ...


# spawn(argv, on_exit) starts argv and later calls on_exit(returncode, stderr_lines)
# once on the main loop. It raises OSError when the program can't be started.
Spawn = Callable[[list[str], Callable[[int, list[str]], None]], ProcessHandle]
# on_done(audio_path, error): the final file (None if there is none) and a
# message for anything that went wrong.
StopCallback = Callable[[Path | None, str | None], None]


@dataclass
class _Segment:
    path: Path
    handle: ProcessHandle | None = None
    # Set when we stopped it ourselves, so its exit is not reported as a failure.
    intentional: bool = False


def segment_path(output_path: Path, index: int) -> Path:
    """The file segment *index* of *output_path* is recorded into."""
    return output_path.parent / f"{output_path.stem}_seg{index:03d}{output_path.suffix}"


def segment_files(output_path: Path) -> list[Path]:
    """The segment files of *output_path* that exist on disk, in recording order."""
    pattern = f"{output_path.stem}_seg[0-9][0-9][0-9]{output_path.suffix}"
    return sorted(output_path.parent.glob(pattern))


def resolve_devices(mode: str) -> tuple[str, str | None]:
    """(mic source, monitor source or None in speaker mode). Raises RecordingError."""
    mic = get_default_source()
    if not mic:
        raise RecordingError("No microphone found. Check audio setup.")
    if mode == "speaker":
        return mic, None
    sink = get_default_sink()
    if not sink:
        raise RecordingError("No audio output device found. Check audio setup.")
    return mic, get_monitor_source(sink)


class Recorder:
    """
    One recording, from start() to stop(). Main-thread only.

    Usage:
        r = Recorder(output_path, on_error=...)
        r.start()            # raises RecordingError
        r.pause(); r.resume()
        r.stop(on_done)      # async: on_done(audio_path, error) once finished
    """

    def __init__(
        self,
        output_path: Path,
        mode: str = "headphones",
        quality: str = "2",
        on_error: Callable[[str], None] | None = None,
        *,
        spawn: Spawn | None = None,
        clock: Callable[[], float] = time.monotonic,
        devices: Callable[[str], tuple[str, str | None]] = resolve_devices,
    ) -> None:
        self._output_path = output_path
        self._mode = mode  # "headphones" = mic + monitor; "speaker" = mic only
        self._quality = quality
        self._on_error = on_error
        self._spawn: Spawn = spawn or gio_spawn
        self._clock = clock
        self._devices = devices

        self._mic: str | None = None
        self._monitor: str | None = None
        self._segments: list[_Segment] = []
        self._current: _Segment | None = None
        self._running = 0  # segment ffmpegs that haven't exited yet
        self._paused = False
        self._failed = False
        self._on_done: StopCallback | None = None
        self._keep = True
        self._finished = False

        # Recorded time: finished segments plus the running one.
        self._recorded = 0.0
        self._segment_started: float | None = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @property
    def elapsed(self) -> int:
        running = 0.0
        if self._segment_started is not None:
            running = self._clock() - self._segment_started
        return int(self._recorded + running)

    @property
    def is_paused(self) -> bool:
        return self._paused

    def start(self) -> None:
        """Resolve the devices and start recording. Raises RecordingError."""
        self._mic, self._monitor = self._devices(self._mode)
        self._output_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path.touch()
        try:
            self._start_segment()
        except RecordingError:
            self._lock_path.unlink(missing_ok=True)
            raise
        logger.info("Recording started -> %s", self._output_path)

    def pause(self) -> None:
        if self._paused or self._current is None:
            return
        self._paused = True
        self._close_current()
        logger.info("Recording paused (segment %d)", len(self._segments) - 1)

    def resume(self) -> None:
        if not self._paused or self._on_done is not None:
            return
        self._paused = False
        try:
            self._start_segment()
        except RecordingError as exc:
            self._report_failure(str(exc))
            return
        logger.info("Recording resumed (segment %d)", len(self._segments) - 1)

    def stop(self, on_done: StopCallback, keep: bool = True) -> None:
        """Stop recording; once every ffmpeg has exited, join (or, with
        ``keep=False``, delete) the segments and call ``on_done``."""
        if self._on_done is not None:
            return
        self._on_done = on_done
        self._keep = keep
        if self._current is not None:
            self._close_current()
        self._maybe_finish()

    # ------------------------------------------------------------------
    # Segments
    # ------------------------------------------------------------------

    @property
    def _lock_path(self) -> Path:
        return self._output_path.parent / LOCK_NAME

    def _start_segment(self) -> None:
        seg = _Segment(segment_path(self._output_path, len(self._segments)))
        if self._mic is None:
            raise RecordingError("Audio devices are not resolved")
        if self._monitor is None:
            cmd = build_ffmpeg_command_mic_only(self._mic, seg.path, quality=self._quality)
        else:
            cmd = build_ffmpeg_command(self._mic, self._monitor, seg.path, quality=self._quality)
        try:
            seg.handle = self._spawn(cmd, lambda rc, err: self._on_segment_exit(seg, rc, err))
        except OSError as exc:
            raise RecordingError(f"Could not start ffmpeg ({exc}). Is ffmpeg installed?") from None
        self._segments.append(seg)
        self._current = seg
        self._running += 1
        self._segment_started = self._clock()
        logger.info("ffmpeg segment %d -> %s", len(self._segments) - 1, seg.path)

    def _close_current(self) -> None:
        """Stop the running segment on purpose and bank its recorded time."""
        seg, self._current = self._current, None
        self._bank_elapsed()
        if seg is None or seg.handle is None:
            return
        seg.intentional = True
        seg.handle.terminate()

    def _bank_elapsed(self) -> None:
        if self._segment_started is None:
            return
        self._recorded += self._clock() - self._segment_started
        self._segment_started = None

    def _on_segment_exit(self, seg: _Segment, returncode: int, stderr: list[str]) -> None:
        self._running -= 1
        if not seg.intentional:
            if self._current is seg:
                self._current = None
                self._bank_elapsed()
            detail = f": {' '.join(stderr)[-300:]}" if stderr else ""
            self._report_failure(f"ffmpeg exited unexpectedly (code {returncode}){detail}")
        self._maybe_finish()

    def _report_failure(self, msg: str) -> None:
        if self._failed or self._on_done is not None:
            return
        self._failed = True
        logger.error("Recording failed: %s", msg)
        if self._on_error:
            self._on_error(msg)

    # ------------------------------------------------------------------
    # Finishing
    # ------------------------------------------------------------------

    def _maybe_finish(self) -> None:
        if self._on_done is None or self._running > 0 or self._finished:
            return
        self._finished = True
        if self._keep:
            self._join()
        else:
            self._discard()

    def _join(self) -> None:
        paths = [s.path for s in self._segments]
        recorded = [p for p in paths if p.exists() and p.stat().st_size > 0]
        for empty in set(paths) - set(recorded):
            empty.unlink(missing_ok=True)

        if not recorded:
            self._done(None, "No audio was recorded.")
            return
        if len(recorded) == 1:
            recorded[0].replace(self._output_path)
            self._done(self._output_path, None)
            return

        list_path = self._output_path.parent / f"{self._output_path.stem}_concat.txt"
        list_path.write_text(concat_list_text(recorded), encoding="utf-8")

        def joined(returncode: int, stderr: list[str]) -> None:
            list_path.unlink(missing_ok=True)
            if returncode != 0:
                detail = " ".join(stderr)[-300:] or f"code {returncode}"
                self._done(
                    None,
                    f"Could not join the recording's segments ({detail}). "
                    f"They were kept in {self._output_path.parent}.",
                )
                return
            for seg in recorded:
                seg.unlink(missing_ok=True)
            logger.info("Segments joined -> %s", self._output_path)
            self._done(self._output_path, None)

        try:
            self._spawn(build_concat_command(list_path, self._output_path), joined)
        except OSError as exc:
            joined(-1, [str(exc)])

    def _discard(self) -> None:
        for seg in self._segments:
            seg.path.unlink(missing_ok=True)
        self._output_path.unlink(missing_ok=True)
        self._lock_path.unlink(missing_ok=True)
        try:
            self._output_path.parent.rmdir()
        except OSError:
            pass  # not empty (other files): leave it
        self._finish_callback(None, None)

    def _done(self, audio: Path | None, error: str | None) -> None:
        self._lock_path.unlink(missing_ok=True)
        self._finish_callback(audio, error)

    def _finish_callback(self, audio: Path | None, error: str | None) -> None:
        on_done = self._on_done
        assert on_done is not None
        on_done(audio, error)


# ----------------------------------------------------------------------
# Gio-backed process spawning (the default Spawn)
# ----------------------------------------------------------------------


class _GioProcess:
    """A process started by ``gio_spawn``; ``terminate()`` escalates to a kill."""

    def __init__(self, proc: Any) -> None:
        self._proc = proc
        self.exited = False

    def terminate(self) -> None:
        if self.exited:
            return
        from gi.repository import GLib

        # SIGTERM lets ffmpeg finish writing the file; kill it if it hangs.
        self._proc.send_signal(signal.SIGTERM)
        GLib.timeout_add_seconds(_TERMINATE_GRACE_S, self._kill_if_running)

    def _kill_if_running(self) -> bool:
        if not self.exited:
            logger.warning("ffmpeg did not exit in time; killing it")
            self._proc.force_exit()
        return False


def gio_spawn(argv: list[str], on_exit: Callable[[int, list[str]], None]) -> _GioProcess:
    """Start *argv* under Gio.Subprocess; ``on_exit`` runs on the main loop."""
    from gi.repository import Gio, GLib

    try:
        proc = Gio.Subprocess.new(
            argv, Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_PIPE
        )
    except GLib.Error as exc:
        raise OSError(exc.message) from None
    handle = _GioProcess(proc)

    def finished(p: Any, res: Any) -> None:
        stderr = ""
        try:
            _, _, stderr = p.communicate_utf8_finish(res)
        except GLib.Error as exc:
            logger.debug("Reading ffmpeg output failed: %s", exc.message)
        handle.exited = True
        lines = [line for line in (stderr or "").splitlines() if line.strip()]
        for line in lines:
            logger.debug("ffmpeg: %s", line)
        returncode = p.get_exit_status() if p.get_if_exited() else -p.get_term_sig()
        on_exit(returncode, lines[-_STDERR_LINES:])

    # communicate() collects stderr and completes once the process has exited.
    proc.communicate_utf8_async(None, None, finished)
    return handle
