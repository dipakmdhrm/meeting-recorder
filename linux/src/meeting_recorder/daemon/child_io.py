"""
The line protocol and process plumbing shared by the daemon's short-lived children.

The ``--process`` and ``--install`` children report back on stdout, one
``PREFIX:payload`` line per message (``emit`` on the child side, ``parse_line``
on the daemon side); anything else on stdout is ignored. ``spawn_child`` starts
a child with ``Gio.Subprocess`` (fork+exec, never a bare fork) and reads its
pipes on the GLib main loop, so every callback runs on the daemon's main thread.

Both children run their real work through subprocesses that inherit fd 2, so the
actual failure reason (pip's ``externally-managed-environment``,
ffmpeg/cmake/sudo errors) lands on the child's stderr. ``spawn_child`` keeps the
last lines of it, and ``failure_message`` logs them and appends a tail to the
error so the reason isn't opaque.
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable

logger = logging.getLogger(__name__)

_MAX_LINES = 20
_PREFIXES = ("STATUS", "USAGE", "RESULT", "ERROR")


def emit(prefix: str, text: str) -> None:
    """Child side: write one protocol line, newlines collapsed."""
    sys.stdout.write(f"{prefix}:{text.replace(chr(10), ' ')}\n")
    sys.stdout.flush()


def parse_line(line: str) -> tuple[str, str] | None:
    """Split a protocol line into ``(prefix, payload)``; None for any other output."""
    prefix, sep, payload = line.partition(":")
    if not sep or prefix not in _PREFIXES:
        return None
    return prefix, payload


def stderr_tail(lines: list[str], limit: int = 400) -> str:
    """Single-line tail of captured stderr, capped to ``limit`` characters."""
    return " ".join(lines)[-limit:]


def failure_message(message: str, stderr_lines: list[str], what: str) -> str:
    """Log the child's stderr and append its tail to ``message``."""
    if not stderr_lines:
        return message
    logger.warning("%s stderr: %s", what, " | ".join(stderr_lines))
    tail = stderr_tail(stderr_lines)
    return f"{message} — {tail}" if message else tail


class ChildHandle:
    """A running child; ``cancel()`` kills it and suppresses its exit callback."""

    def __init__(self, proc) -> None:
        self._proc = proc
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True
        try:
            self._proc.force_exit()
        except Exception:  # already exited
            pass


def spawn_child(
    args: list[str],
    *,
    on_message: Callable[[str, str], None],
    on_exit: Callable[[list[str]], None],
) -> ChildHandle:
    """Run ``meeting_recorder <args>`` and stream its protocol lines back.

    ``on_message(prefix, payload)`` fires per protocol line; ``on_exit`` fires
    once after stdout closes and the child is reaped, with the last stderr
    lines, unless the child was cancelled.
    """
    from gi.repository import Gio, GLib

    proc = Gio.Subprocess.new(
        [sys.executable, "-m", "meeting_recorder", *args],
        Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_PIPE,
    )
    handle = ChildHandle(proc)
    stderr_lines: list[str] = []

    def read_lines(pipe, on_line: Callable[[str], None], on_eof: Callable[[], None]) -> None:
        stream = Gio.DataInputStream.new(pipe)

        def on_read(s, res) -> None:
            try:
                line, _ = s.read_line_finish_utf8(res)
            except GLib.Error:
                line = None
            if line is None:
                on_eof()
                return
            on_line(line)
            s.read_line_async(GLib.PRIORITY_DEFAULT, None, on_read)

        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, on_read)

    def on_stdout_line(line: str) -> None:
        parsed = parse_line(line)
        if parsed is not None:
            on_message(*parsed)

    def on_stderr_line(line: str) -> None:
        text = line.strip()
        if not text:
            return
        stderr_lines.append(text)
        del stderr_lines[:-_MAX_LINES]

    def on_reaped(p, res) -> None:
        try:
            p.wait_finish(res)
        except GLib.Error:
            pass
        if handle.cancelled:
            return
        on_exit(stderr_lines)

    read_lines(proc.get_stderr_pipe(), on_stderr_line, lambda: None)
    read_lines(proc.get_stdout_pipe(), on_stdout_line, lambda: proc.wait_async(None, on_reaped))
    return handle
