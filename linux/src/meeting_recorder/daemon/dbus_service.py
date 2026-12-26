"""
The D-Bus Engine service: the daemon<->window boundary.

Exposes ``io.github.dipakmdhrm.MeetingRecorder.Engine`` on the session bus.
Method calls from the window process are routed through the
``core/engine_api`` handler table to the in-daemon ``Engine``;
state changes are pushed back as ``SnapshotChanged`` signals (plus ``Error`` /
``Output`` / ``OpenUseExisting`` / ``PresentWindow`` / ``ShowLibrary``). Also owns the single
window child: ``OpenWindow`` spawns it, or presents the one already running.

This module is GTK-free (``Gio``/``GLib`` only) and is not unit-tested — it
needs a real session bus. The interface table and its handlers
(``core/engine_api``) and the snapshot payload (``core/wire``) are unit-tested
separately.
"""

from __future__ import annotations

import logging
import sys

from gi.repository import Gio, GLib

from ..core.engine_api import (
    ENGINE_IFACE,
    ENGINE_NAME,
    ENGINE_PATH,
    METHODS,
    introspection_xml,
    method_handlers,
)
from ..core.run_mode import LIBRARY_FLAG, WINDOW_FLAG
from .engine import Engine

logger = logging.getLogger(__name__)


class EngineService:
    """Publishes the Engine on D-Bus and supervises the window child."""

    def __init__(
        self,
        engine: Engine,
        on_quit,
        on_reload_config,
        install_manager=None,
    ) -> None:
        self._engine = engine
        self._install_manager = install_manager
        self._conn: Gio.DBusConnection | None = None
        self._reg_id = 0
        self._owner_id = 0
        self._window_proc: Gio.Subprocess | None = None
        self._handlers = method_handlers(
            engine,
            reload_config=on_reload_config,
            open_window=self.open_window,
            start_install=self._start_install,
            get_installs=self._get_installs,
            quit=on_quit,
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._conn = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        node = Gio.DBusNodeInfo.new_for_xml(introspection_xml())
        self._reg_id = self._conn.register_object(
            ENGINE_PATH, node.interfaces[0], self._on_method, None, None
        )
        self._owner_id = Gio.bus_own_name_on_connection(
            self._conn,
            ENGINE_NAME,
            Gio.BusNameOwnerFlags.NONE,
            None,
            self._on_name_lost,
        )
        logger.info("Engine service registered at %s", ENGINE_PATH)

    def _on_name_lost(self, _conn, _name) -> None:
        # Another daemon owns the name (or the bus went away). A second daemon
        # must not fight for it — log and let this one exit cleanly.
        logger.warning(
            "Lost/failed to acquire bus name %s — another daemon is running", ENGINE_NAME
        )

    # ------------------------------------------------------------------
    # Signals pushed to the window
    # ------------------------------------------------------------------

    def emit_snapshot(self) -> None:
        self._emit("SnapshotChanged", GLib.Variant("(s)", (self._engine.snapshot_json(),)))

    def emit_error(self, msg: str) -> None:
        self._emit("Error", GLib.Variant("(s)", (msg,)))

    def emit_output(self, text: str) -> None:
        self._emit("Output", GLib.Variant("(s)", (text,)))

    def emit_install_progress(self, key: str, text: str) -> None:
        self._emit("InstallProgress", GLib.Variant("(ss)", (key, text)))

    def emit_install_finished(self, key: str, ok: bool, message: str) -> None:
        self._emit("InstallFinished", GLib.Variant("(sbs)", (key, ok, message)))

    def _emit_present(self) -> None:
        self._emit("PresentWindow", None)

    def _emit(self, name: str, body) -> None:
        if self._conn is None:
            return
        try:
            self._conn.emit_signal(None, ENGINE_PATH, ENGINE_IFACE, name, body)
        except GLib.Error as exc:
            logger.debug("Failed to emit %s: %s", name, exc)

    # ------------------------------------------------------------------
    # Window supervision
    # ------------------------------------------------------------------

    def open_window(self, library: bool = False, activation_token: str = "") -> None:
        """Spawn the window, or present it if one is already running.

        ``library`` opens it on the Library page. ``activation_token`` (from a
        notification click) lets a newly spawned window take focus on Wayland.
        """
        if self._window_proc is not None:
            # PresentWindow first: a window from before ShowLibrary existed
            # ignores that signal but still comes to the front.
            self._emit_present()
            if library:
                self._emit("ShowLibrary", None)
            return
        self._spawn_window(library, activation_token)

    def _spawn_window(self, library: bool, activation_token: str) -> None:
        # fork+exec a fresh interpreter — NEVER a bare fork (the daemon has
        # threads, D-Bus connections and a live ffmpeg child that must not be
        # inherited). Gio.Subprocess does fork+exec.
        argv = [sys.executable, "-m", "meeting_recorder", WINDOW_FLAG]
        if library:
            argv.append(LIBRARY_FLAG)
        launcher = Gio.SubprocessLauncher.new(Gio.SubprocessFlags.NONE)
        if activation_token:
            launcher.setenv("XDG_ACTIVATION_TOKEN", activation_token, True)
        try:
            proc = launcher.spawnv(argv)
            self._window_proc = proc
            proc.wait_async(None, self._on_window_exit)
        except GLib.Error as exc:
            logger.error("Failed to spawn window: %s", exc)
            self._window_proc = None

    def _on_window_exit(self, proc, result) -> None:
        try:
            proc.wait_finish(result)  # reap — no zombies
        except GLib.Error:
            pass
        if proc is self._window_proc:
            self._window_proc = None

    def shutdown_window(self) -> None:
        """Terminate the window child, if any, before the daemon exits.

        A kept-in-memory (hidden) window would otherwise be orphaned and linger
        after the daemon quits. The window also self-exits when it sees the bus
        name vanish; this makes the cleanup immediate on a clean quit.
        """
        proc = self._window_proc
        if proc is None:
            return
        self._window_proc = None
        try:
            proc.force_exit()
        except GLib.Error as exc:
            logger.debug("Failed to terminate window child: %s", exc)

    # ------------------------------------------------------------------
    # Method dispatch (window -> engine)
    # ------------------------------------------------------------------

    def _on_method(self, _conn, _sender, _path, _iface, method, params, invocation):
        handler = self._handlers.get(method)
        if handler is None:
            invocation.return_value(None)
            return
        args = params.unpack() if params is not None else ()
        out_sig = METHODS[method][1]
        if not out_sig:
            # Nothing to return: reply first so the caller never waits on the
            # work (Quit tears the daemon down inside its handler).
            invocation.return_value(None)
            self._run(method, handler, args)
            return
        result = self._run(method, handler, args)
        invocation.return_value(GLib.Variant(f"({out_sig})", (result or "",)))

    @staticmethod
    def _run(method: str, handler, args: tuple):
        try:
            return handler(*args)
        except Exception:
            logger.exception("Engine method %s failed", method)
            return None

    def _start_install(self, spec: str) -> None:
        if self._install_manager is None:
            return
        try:
            self._install_manager.start(spec)
        except ValueError as exc:
            logger.warning("Rejected install request: %s", exc)

    def _get_installs(self) -> str:
        return self._install_manager.running_json() if self._install_manager else "[]"
