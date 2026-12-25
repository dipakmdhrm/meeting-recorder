"""
Client-side proxy to the daemon's Engine (the window process talks through this).

Wraps the ``io.github.dipakmdhrm.MeetingRecorder.Engine`` D-Bus interface: the
window issues commands with ``call(method, *args)`` (fire-and-forget) or
``call_value`` (synchronous, for the few methods that return a value), and
receives state as ``SnapshotChanged`` (and Error/Output/OpenUseExisting/
PresentWindow/ShowLibrary) signals.

GTK-free itself (``Gio``/``GLib`` only); it is constructed by ``window_app.py``
and handed to ``MainWindow``. Not unit-tested — it needs a live bus and the
running daemon on the other end.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from gi.repository import Gio, GLib

from ..core.engine_api import ENGINE_IFACE, ENGINE_NAME, ENGINE_PATH, METHODS

logger = logging.getLogger(__name__)


class EngineProxy:
    def __init__(
        self,
        *,
        on_snapshot: Callable[[str], None],
        on_error: Callable[[str], None],
        on_output: Callable[[str], None],
        on_open_use_existing: Callable[[], None],
        on_present: Callable[[], None],
        on_show_library: Callable[[], None] = lambda: None,
        on_daemon_gone: Callable[[], None] = lambda: None,
    ) -> None:
        self._on_snapshot = on_snapshot
        self._on_error = on_error
        self._on_output = on_output
        self._on_open_use_existing = on_open_use_existing
        self._on_present = on_present
        self._on_show_library = on_show_library
        self._on_daemon_gone = on_daemon_gone
        # Install signals go to whatever Settings/Models page is currently open;
        # it (un)registers itself here since it is created and destroyed on demand.
        self._install_listeners: list = []
        self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._conn.signal_subscribe(
            ENGINE_NAME,
            ENGINE_IFACE,
            None,  # all signals
            ENGINE_PATH,
            None,
            Gio.DBusSignalFlags.NONE,
            self._on_signal,
        )
        # A window must never outlive its daemon: watch the Engine bus name and
        # exit if the daemon that spawned us quits or crashes, so a hidden
        # (kept-in-memory) window can't linger and double up on the next daemon's
        # PresentWindow broadcast. Only a name seen owned and then lost counts,
        # so a startup race before the daemon owns it can't close the window.
        self._daemon_seen = False
        self._watch_id = Gio.bus_watch_name_on_connection(
            self._conn,
            ENGINE_NAME,
            Gio.BusNameWatcherFlags.NONE,
            self._on_daemon_appeared,
            self._on_daemon_vanished,
        )

    # ------------------------------------------------------------------
    # Daemon liveness (bus-name owner) watch
    # ------------------------------------------------------------------

    def _on_daemon_appeared(self, _conn, _name, _owner) -> None:
        self._daemon_seen = True

    def _on_daemon_vanished(self, _conn, _name) -> None:
        if self._daemon_seen:
            logger.info("Daemon gone — window exiting to avoid orphaning")
            self._on_daemon_gone()

    # ------------------------------------------------------------------
    # Signals from the daemon
    # ------------------------------------------------------------------

    def _on_signal(self, _conn, _sender, _path, _iface, signal_name, params):
        if signal_name == "SnapshotChanged":
            self._on_snapshot(params.unpack()[0])
        elif signal_name == "Error":
            self._on_error(params.unpack()[0])
        elif signal_name == "Output":
            self._on_output(params.unpack()[0])
        elif signal_name == "OpenUseExisting":
            self._on_open_use_existing()
        elif signal_name == "PresentWindow":
            self._on_present()
        elif signal_name == "ShowLibrary":
            self._on_show_library()
        elif signal_name == "InstallProgress":
            key, text = params.unpack()
            for listener in list(self._install_listeners):
                listener.on_install_progress(key, text)
        elif signal_name == "InstallFinished":
            key, ok, message = params.unpack()
            for listener in list(self._install_listeners):
                listener.on_install_finished(key, ok, message)

    # ------------------------------------------------------------------
    # Method calls (names and signatures from core/engine_api.METHODS)
    # ------------------------------------------------------------------

    @staticmethod
    def _body(method: str, args: tuple):
        in_sig = METHODS[method][0]
        return GLib.Variant(f"({in_sig})", args) if in_sig else None

    def call(self, method: str, *args) -> None:
        """Fire-and-forget call of an Engine method."""
        self._conn.call(
            ENGINE_NAME,
            ENGINE_PATH,
            ENGINE_IFACE,
            method,
            self._body(method, args),
            None,
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
        )

    def call_value(self, method: str, *args) -> str:
        """Synchronous call of an Engine method that returns a string ("" on failure)."""
        try:
            result = self._conn.call_sync(
                ENGINE_NAME,
                ENGINE_PATH,
                ENGINE_IFACE,
                method,
                self._body(method, args),
                GLib.VariantType.new(f"({METHODS[method][1]})"),
                Gio.DBusCallFlags.NONE,
                -1,
                None,
            )
        except GLib.Error as exc:
            logger.error("Engine.%s failed: %s", method, exc)
            return ""
        return result.unpack()[0]

    # --- install signal listeners (the Settings Models page, while open) ---
    def add_install_listener(self, listener) -> None:
        self._install_listeners.append(listener)

    def remove_install_listener(self, listener) -> None:
        if listener in self._install_listeners:
            self._install_listeners.remove(listener)
