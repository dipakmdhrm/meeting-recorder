"""
A wrapper around 'notify-send' (libnotify), kept only for daemons from earlier versions.

The daemon now notifies over D-Bus itself (``daemon/notifier.py``). A daemon still running from
before an upgrade imports this module lazily from the new code on disk, so it must stay with the
same signature.
"""

from __future__ import annotations

import logging
import subprocess

from ..config.defaults import APP_ID

logger = logging.getLogger(__name__)


def notify(
    summary: str,
    body: str = "",
    app_name: str = "Meeting Recorder",
    icon: str = "meeting-recorder",
) -> None:
    """Send a desktop notification using notify-send (libnotify)."""
    cmd = [
        "notify-send",
        "--app-name",
        app_name,
        "--icon",
        icon,
        # Lets GNOME Shell group the notifications under the app.
        f"--hint=string:desktop-entry:{APP_ID}",
        summary,
    ]
    if body:
        cmd.append(body)

    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except FileNotFoundError:
        logger.warning("notify-send not found; notifications unavailable")
    except Exception as exc:
        logger.warning("Failed to send notification: %s", exc)
