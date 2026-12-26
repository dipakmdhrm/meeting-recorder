"""
Desktop notifications from the daemon, over ``org.freedesktop.Notifications``.

Sends ``Notify`` on the daemon's session-bus connection (no ``notify-send``
process per notification) and, because the daemon is always running, listens
for ``ActionInvoked`` itself, which is what makes the notification buttons
work. What the notifications say, the ``Notify`` arguments and the id -> handler
bookkeeping live in the pure ``notification_model``.

GTK-free (``Gio``/``GLib`` only) and not unit-tested: it needs a session bus
and a notification server.
"""

from __future__ import annotations

import logging
from pathlib import Path

from gi.repository import Gio, GLib

from ..config.defaults import APP_ID, APP_NAME
from .notification_model import ActionHandler, ActionRegistry, Notification, notify_params

logger = logging.getLogger(__name__)

_NAME = "org.freedesktop.Notifications"
_PATH = "/org/freedesktop/Notifications"
_IFACE = "org.freedesktop.Notifications"
_ICON = "meeting-recorder"


class Notifier:
    def __init__(self) -> None:
        self._conn: Gio.DBusConnection | None = None
        self._registry = ActionRegistry()
        # GNOME and KDE render the body as markup; corrected by GetCapabilities.
        self._markup = True

    def start(self) -> None:
        try:
            self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error as exc:
            logger.warning("Notifications unavailable: %s", exc)
            return
        for signal, callback in (
            ("ActionInvoked", self._on_action_invoked),
            ("ActivationToken", self._on_activation_token),
            ("NotificationClosed", self._on_closed),
        ):
            self._conn.signal_subscribe(
                _NAME, _IFACE, signal, _PATH, None, Gio.DBusSignalFlags.NONE, callback
            )
        self._conn.call(
            _NAME,
            _PATH,
            _IFACE,
            "GetCapabilities",
            None,
            GLib.VariantType("(as)"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            self._on_capabilities,
        )

    def send(self, note: Notification, handlers: dict[str, ActionHandler] | None = None) -> None:
        """Show ``note``; ``handlers`` maps its action keys to what they do."""
        if self._conn is None:
            return
        app_name, replaces_id, icon, summary, body, actions, hints, timeout = notify_params(
            note, app_name=APP_NAME, app_id=APP_ID, icon=_ICON, markup=self._markup
        )
        params = GLib.Variant(
            "(susssasa{sv}i)",
            (
                app_name,
                replaces_id,
                icon,
                summary,
                body,
                actions,
                {name: GLib.Variant(sig, value) for name, (sig, value) in hints.items()},
                timeout,
            ),
        )
        self._conn.call(
            _NAME,
            _PATH,
            _IFACE,
            "Notify",
            params,
            GLib.VariantType("(u)"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            self._on_sent,
            handlers or {},
        )

    def _on_sent(self, conn, result, handlers: dict[str, ActionHandler]) -> None:
        try:
            (notification_id,) = conn.call_finish(result).unpack()
        except GLib.Error as exc:
            logger.warning("Failed to send notification: %s", exc)
            return
        self._registry.add(notification_id, handlers)

    def _on_capabilities(self, conn, result) -> None:
        try:
            (caps,) = conn.call_finish(result).unpack()
        except GLib.Error as exc:
            logger.info("Notification server capabilities unknown: %s", exc)
            return
        self._markup = "body-markup" in caps

    def _on_action_invoked(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        notification_id, key = params.unpack()
        try:
            self._registry.invoke(notification_id, key)
        except Exception:
            logger.exception("Notification action %s failed", key)

    def _on_activation_token(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        notification_id, token = params.unpack()
        self._registry.set_token(notification_id, token)

    def _on_closed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        notification_id, _reason = params.unpack()
        self._registry.forget(notification_id)


def open_with_default_app(path: Path, activation_token: str = "") -> None:
    """Open a file or folder in the user's default app for it."""
    context = Gio.AppLaunchContext()
    if activation_token:
        # Lets the launched app take focus (Wayland) instead of a "ready" banner.
        context.setenv("XDG_ACTIVATION_TOKEN", activation_token)
        context.setenv("DESKTOP_STARTUP_ID", activation_token)
    uri = Gio.File.new_for_path(str(path)).get_uri()

    def _done(_source, result) -> None:
        try:
            Gio.AppInfo.launch_default_for_uri_finish(result)
        except GLib.Error as exc:
            logger.warning("Failed to open %s: %s", path, exc)

    Gio.AppInfo.launch_default_for_uri_async(uri, context, None, _done)
