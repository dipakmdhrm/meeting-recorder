"""
Pure policy for the daemon's desktop notifications.

What each notification says and which buttons it offers, the arguments of the
``org.freedesktop.Notifications.Notify`` call, and the bookkeeping that routes
an ``ActionInvoked`` signal back to the handler of the notification it came
from. ``notifier.py`` does the D-Bus side; everything here is GLib-free and
unit-tested.

The ``desktop-entry`` hint is what lets GNOME Shell group our notifications:
without it the shell can't map them to an app (the daemon has no window), falls
back to one source per sender PID and app name, and never stacks them.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

# Action keys. "default" is the spec's key for a click on the notification body.
DEFAULT = "default"
RECORD_HEADPHONES = "record_headphones"
RECORD_SPEAKER = "record_speaker"
OPEN_NOTES = "open_notes"
OPEN_FOLDER = "open_folder"
OPEN_LIBRARY = "open_library"

# Notifications left in the tray are never closed, so their handlers would pile
# up over a long session; only the newest ones are kept clickable.
MAX_TRACKED = 50

# Handlers get the activation token the server sent with the click ("" if none)
# so the window or app they open can take focus on Wayland.
ActionHandler = Callable[[str], None]


@dataclass(frozen=True)
class Notification:
    summary: str
    body: str = ""
    # (key, label) pairs, in the order the buttons appear.
    actions: tuple[tuple[str, str], ...] = ()
    # Action key -> the file or folder that action opens.
    open_paths: dict[str, Path] = field(default_factory=dict)


def call_detected() -> Notification:
    return Notification(
        summary="Call Detected",
        body="A call may have started. Start recording now?",
        actions=(
            (DEFAULT, "Open Meeting Recorder"),
            (RECORD_HEADPHONES, "Record (Headphones)"),
            (RECORD_SPEAKER, "Record (Speaker)"),
        ),
    )


def recordings_recovered(folder_names: Sequence[str]) -> Notification:
    return Notification(
        summary="Recovered an interrupted recording",
        body="\n".join(folder_names) + "\nOpen the Library to process it.",
        actions=((DEFAULT, "Open Library"), (OPEN_LIBRARY, "Open Library")),
    )


def processing_complete(transcript_path: Path | None, notes_path: Path | None) -> Notification:
    """The "Meeting Recorded" notification for a finished job.

    Offers "Open Notes" when the notes were written and "Open Folder" for the
    meeting folder; a body click opens the notes, else the transcript.
    """
    written = [p for p in (transcript_path, notes_path) if p]
    body = "\n".join(str(p) for p in written) if written else "Processing complete."
    existing = [p for p in (notes_path, transcript_path) if p and p.exists()]
    if not existing:
        return Notification(summary="Meeting Recorded", body=body)

    open_paths = {DEFAULT: existing[0], OPEN_FOLDER: existing[0].parent}
    actions = [(DEFAULT, "Open")]
    if notes_path in existing:
        open_paths[OPEN_NOTES] = notes_path
        actions.append((OPEN_NOTES, "Open Notes"))
    actions.append((OPEN_FOLDER, "Open Folder"))
    return Notification(
        summary="Meeting Recorded", body=body, actions=tuple(actions), open_paths=open_paths
    )


def notify_params(
    note: Notification, *, app_name: str, app_id: str, icon: str, markup: bool
) -> tuple[str, int, str, str, str, list[str], dict[str, tuple[str, Any]], int]:
    """Arguments of ``Notify`` (signature ``susssasa{sv}i``).

    Hints are returned as ``name -> (variant signature, value)`` for the caller
    to wrap. ``markup`` says the server renders the body as markup (GNOME and
    KDE do), in which case it is escaped so a path with ``&`` or ``<`` shows as
    typed instead of breaking the body.
    """
    body = escape(note.body) if markup else note.body
    actions = [part for pair in note.actions for part in pair]
    hints = {"desktop-entry": ("s", app_id)}
    return (app_name, 0, icon, note.summary, body, actions, hints, -1)


class ActionRegistry:
    """Maps the ids of our live notifications to their action handlers."""

    def __init__(self, limit: int = MAX_TRACKED) -> None:
        self._limit = limit
        self._handlers: OrderedDict[int, dict[str, ActionHandler]] = OrderedDict()
        self._tokens: dict[int, str] = {}

    def add(self, notification_id: int, handlers: dict[str, ActionHandler]) -> None:
        if not handlers:
            return
        self._handlers[notification_id] = handlers
        while len(self._handlers) > self._limit:
            oldest, _ = self._handlers.popitem(last=False)
            self._tokens.pop(oldest, None)

    def set_token(self, notification_id: int, token: str) -> None:
        """Remember the activation token sent just before an action."""
        if notification_id not in self._handlers:
            return
        self._tokens[notification_id] = token

    def invoke(self, notification_id: int, key: str) -> bool:
        """Run the handler for ``key``; False if the id or key isn't ours.

        Notification ids are shared by every app on the bus, so a signal for
        another app's notification simply finds nothing here.
        """
        handler = self._handlers.get(notification_id, {}).get(key)
        token = self._tokens.pop(notification_id, "")
        if handler is None:
            return False
        handler(token)
        return True

    def forget(self, notification_id: int) -> None:
        self._handlers.pop(notification_id, None)
        self._tokens.pop(notification_id, None)

    def __len__(self) -> int:
        return len(self._handlers)
