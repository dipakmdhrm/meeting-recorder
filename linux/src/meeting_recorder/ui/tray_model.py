"""
Pure tray icon/menu policy.

Kept GTK-free and gi-free (no ``gi`` import) so it can be unit-tested without
PyGObject — the CI test environment installs only pytest. The D-Bus
StatusNotifierItem wiring that consumes these lives in ``tray.py``.
"""

from __future__ import annotations

from collections.abc import Callable

# Delay before repeating a NewIcon, chosen to land after the host's refresh
# window (see IconSignaller).
ICON_RESEND_MS = 500


class IconSignaller:
    """Tracks the tray icon and decides when to emit ``NewIcon``.

    The GNOME AppIndicator extension drops a ``NewIcon`` that arrives while it is
    still refreshing after the previous one (~100 ms: a 30 ms batch, the property
    fetch, a 60 ms emit delay), and nothing redelivers it. Emitting on every
    engine change (each job status line) kept that window open, so the final
    "job done" change was lost and the processing icon stuck. So: emit only when
    the icon actually changes, and repeat it once after ``resend_ms`` in case two
    real changes landed close together. A newer change supersedes the pending
    repeat.

    ``schedule(ms, fn)`` runs ``fn`` once after ``ms`` and returns a handle for
    ``cancel(handle)``; injected so this stays GLib-free and testable.
    """

    def __init__(
        self,
        initial: str,
        emit: Callable[[], None],
        schedule: Callable[[int, Callable[[], None]], object],
        cancel: Callable[[object], None],
        resend_ms: int = ICON_RESEND_MS,
    ) -> None:
        self.name = initial
        self._emit = emit
        self._schedule = schedule
        self._cancel = cancel
        self._resend_ms = resend_ms
        self._pending: object | None = None

    def set_icon(self, name: str) -> None:
        if name == self.name:
            return
        self.name = name
        self._emit()
        if self._pending is not None:
            self._cancel(self._pending)
        self._pending = self._schedule(self._resend_ms, self._resend)

    def _resend(self) -> None:
        self._pending = None
        self._emit()


def icon_for_state(recording_state: str, jobs: list) -> str:
    """Return the bundled icon basename for the current state.

    Priority: recording > paused > jobs processing > idle. The returned name is
    both the StatusNotifierItem ``IconName`` and the basename ``tray.py`` uses to
    locate the matching ``assets/tray/<name>-<size>.png`` pixmaps.
    """
    if recording_state == "recording":
        return "meeting-recorder-recording"
    if recording_state == "paused":
        return "meeting-recorder-paused"
    if jobs:
        return "meeting-recorder-processing"
    return "meeting-recorder"


def build_menu_model(recording_state: str, jobs: list) -> list[dict]:
    """Build the tray menu as a flat list of item descriptors.

    Pure — no GTK or window references — so it can be unit-tested. Each item is
    one of:
      - ``{"type": "action", "label": str, "action": str, "enabled": bool}``
      - ``{"type": "action", "label": str, "action": "cancel_job",
           "job_index": int, "enabled": True}``
      - ``{"type": "label",  "label": str, "enabled": False}``  (inert header)
      - ``{"type": "separator"}``

    Mirrors the GTK3 menu the app used previously.
    """
    items: list[dict] = []

    def action(label: str, act: str) -> None:
        items.append({"type": "action", "label": label, "action": act, "enabled": True})

    # Recording controls reflect the current recording state.
    if recording_state == "idle":
        action("Record (Headphones)", "record_headphones")
        action("Record (Speaker)", "record_speaker")
        action("Use Existing Recording", "use_existing")
    elif recording_state == "recording":
        action("Pause Recording", "pause")
        action("Stop Recording", "stop")
        action("Cancel (save recording)", "cancel_save")
        action("Cancel", "cancel")
    elif recording_state == "paused":
        action("Resume Recording", "resume")
        action("Stop Recording", "stop")
        action("Cancel (save recording)", "cancel_save")
        action("Cancel", "cancel")

    # Background-jobs section (only when jobs are active).
    if jobs:
        items.append({"type": "separator"})
        items.append(
            {
                "type": "label",
                "label": f"Processing ({len(jobs)} active)",
                "enabled": False,
            }
        )
        for i, (label, _cancel_fn) in enumerate(jobs):
            items.append(
                {
                    "type": "action",
                    "label": f"  Cancel: {label}",
                    "action": "cancel_job",
                    "job_index": i,
                    "enabled": True,
                }
            )

    # Footer.
    items.append({"type": "separator"})
    action("Open", "show")
    action("Quit", "quit")
    return items


def assign_menu_ids(model: list[dict], next_id: int) -> int:
    """Stamp each item with a unique, monotonically increasing dbusmenu id.

    Returns the next free id so the caller can keep the counter advancing across
    rebuilds. Ids are **never reused**: an id that once addressed, say, the
    "Cancel" action is never handed to a later separator. This matters because
    ``com.canonical.dbusmenu`` hosts cache items by id and *merge* fresh
    properties onto the cached item on layout updates — so reusing an id whose
    type flips (action ↔ separator) leaves stale props behind (e.g. an old label
    surviving on a new separator), which renders as a disabled ghost row. Fresh
    ids force the host to drop the vanished items and add the new ones cleanly.
    """
    for item in model:
        item["id"] = next_id
        next_id += 1
    return next_id
