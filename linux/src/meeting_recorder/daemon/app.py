"""
The daemon entry point (``meeting-recorder --daemon``).

Runs the GTK-free engine, tray, call detector and D-Bus service on a GLib main
loop. This is the always-on process that sits in the system tray; the GTK
window is spawned on demand as a child (see ``dbus_service.EngineService``).
"""

from __future__ import annotations

import logging
import signal
import time

from gi.repository import GLib

from ..config import settings
from ..core.task_runner import TaskRunner
from ..utils.autostart import migrate_autostart_entry
from ..utils.logging_setup import setup_logging
from .dbus_service import EngineService
from .engine import Engine
from .install_manager import InstallManager
from .notification_model import (
    DEFAULT,
    OPEN_LIBRARY,
    RECORD_HEADPHONES,
    RECORD_SPEAKER,
    ActionHandler,
    Notification,
    call_detected,
    processing_complete,
    recordings_recovered,
)
from .notifier import Notifier, open_with_default_app

logger = logging.getLogger(__name__)

# Longest a quit waits for an active recording to be saved (ffmpeg flushing and
# the segments being joined) before exiting anyway.
_QUIT_TIMEOUT_S = 15


class Daemon:
    def __init__(self) -> None:
        self._loop = GLib.MainLoop()
        self._runner = TaskRunner()
        self._tray = None
        self._call_detector = None
        self._quitting = False
        self._quit_done = False
        self._notifier = Notifier()

        self._engine = Engine(
            on_change=self._on_engine_change,
            on_error=self._on_engine_error,
            on_output=self._on_engine_output,
            on_job_complete=self._on_job_complete,
        )
        self._install_manager = InstallManager(
            on_progress=self._on_install_progress,
            on_finished=self._on_install_finished,
        )
        self._service = EngineService(
            self._engine,
            on_quit=self.quit,
            on_reload_config=self._reload_config,
            install_manager=self._install_manager,
        )

    # ------------------------------------------------------------------

    def run(self) -> int:
        setup_logging(role="daemon")
        try:
            settings.migrate_key_to_keyring()
        except Exception as exc:
            logger.warning("API-key keyring migration failed: %s", exc)
        # Safe now that --daemon exists: rewrite a legacy autostart entry so
        # login starts the tray daemon instead of opening a GTK window.
        migrate_autostart_entry()

        self._service.start()
        self._notifier.start()
        self._start_tray()
        self._engine.restore_persisted_jobs()

        cfg = settings.load()
        self._recover_interrupted_recordings(cfg.get("output_folder", "~/meetings"))
        if cfg.get("call_detection_enabled"):
            self._start_call_detector()

        # Clean shutdown on SIGINT/SIGTERM.
        for sig in (signal.SIGINT, signal.SIGTERM):
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, int(sig), self._on_signal)

        logger.info("Daemon started")
        self._loop.run()
        return 0

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        logger.info("Daemon shutting down")
        # Kill the window child first so a kept-in-memory (hidden) window doesn't
        # outlive us and double up on the next daemon's PresentWindow broadcast.
        self._service.shutdown_window()
        if self._call_detector is not None:
            self._call_detector.stop()
        # Save any active recording (keeping the audio) before exiting; the
        # recorder finishes asynchronously on this loop, so keep it running.
        GLib.timeout_add_seconds(_QUIT_TIMEOUT_S, self._finish_quit)
        self._engine.prepare_quit(self._finish_quit)

    def _finish_quit(self) -> bool:
        if self._quit_done:
            return GLib.SOURCE_REMOVE
        self._quit_done = True
        abandoned = self._runner.shutdown(grace_seconds=10)
        if abandoned:
            logger.warning("Exited with unfinished background tasks: %s", ", ".join(abandoned))
        self._loop.quit()
        return GLib.SOURCE_REMOVE

    def _on_signal(self) -> bool:
        self.quit()
        return GLib.SOURCE_REMOVE

    def _recover_interrupted_recordings(self, output_folder: str) -> None:
        from ..audio.recovery import recover_interrupted

        self._runner.submit(
            recover_interrupted,
            output_folder,
            time.time(),
            on_done=self._on_recordings_recovered,
            on_error=lambda exc: logger.warning("Recording recovery failed: %s", exc),
            description="recover interrupted recordings",
        )

    def _on_recordings_recovered(self, folders) -> None:
        if not folders:
            return

        def open_library(token: str) -> None:
            self._service.open_window(library=True, activation_token=token)

        self._notifier.send(
            recordings_recovered([f.name for f in folders]),
            {DEFAULT: open_library, OPEN_LIBRARY: open_library},
        )

    # ------------------------------------------------------------------
    # Notifications
    # ------------------------------------------------------------------

    def _on_job_complete(self, job) -> None:
        note = processing_complete(job.transcript_path, job.notes_path)
        self._notifier.send(note, self._open_path_handlers(note))

    @staticmethod
    def _open_path_handlers(note: Notification) -> dict[str, ActionHandler]:
        return {
            key: (lambda token, p=path: open_with_default_app(p, token))
            for key, path in note.open_paths.items()
        }

    # ------------------------------------------------------------------
    # Tray
    # ------------------------------------------------------------------

    def _start_tray(self) -> None:
        try:
            from ..ui.tray import TrayIcon

            self._tray = TrayIcon(on_command=self._on_tray_command)
            self._on_engine_change()  # initial paint
        except Exception as exc:
            logger.info("Tray unavailable: %s", exc)

    def _on_tray_command(self, action: str, _job_index) -> None:
        # Action ids come from ui/tray_model.build_menu_model. "use_existing"
        # opens the window too; from there the user picks the file.
        eng = self._engine
        handlers = {
            "record_headphones": lambda: eng.start_recording("headphones"),
            "record_speaker": lambda: eng.start_recording("speaker"),
            "pause": eng.pause,
            "resume": eng.resume,
            "stop": eng.stop,
            "cancel_save": eng.cancel_and_save,
            "cancel": eng.cancel_and_discard,
            "show": self._service.open_window,
            "use_existing": self._service.open_window,
            "quit": self.quit,
        }
        handler = handlers.get(action)
        if handler is None:
            logger.warning("Unknown tray action: %s", action)
            return
        handler()

    # ------------------------------------------------------------------
    # Engine event fan-out (tray + window)
    # ------------------------------------------------------------------

    def _on_engine_change(self) -> None:
        if self._tray is not None:
            jobs = [
                (j.label, (lambda jid=j.job_id: self._engine.cancel_job(jid)))
                for j in self._engine.processing_jobs()
            ]
            try:
                self._tray.update(self._engine.state_name(), jobs, self._engine.saving)
            except Exception:
                logger.debug("Tray update failed", exc_info=True)
        self._service.emit_snapshot()

    def _on_engine_error(self, msg: str) -> None:
        self._service.emit_error(msg)

    def _on_engine_output(self, text: str) -> None:
        self._service.emit_output(text)

    # ------------------------------------------------------------------
    # Install fan-out (to the Settings window, if open)
    # ------------------------------------------------------------------

    def _on_install_progress(self, key: str, text: str) -> None:
        self._service.emit_install_progress(key, text)

    def _on_install_finished(self, key: str, ok: bool, message: str) -> None:
        self._service.emit_install_finished(key, ok, message)

    # ------------------------------------------------------------------
    # Config reload (from the window's Settings save)
    # ------------------------------------------------------------------

    def _reload_config(self) -> None:
        cfg = settings.load()
        if cfg.get("call_detection_enabled") and self._call_detector is None:
            self._start_call_detector()
        elif not cfg.get("call_detection_enabled") and self._call_detector is not None:
            self._call_detector.stop()
            self._call_detector = None

    def _start_call_detector(self) -> None:
        try:
            from ..detection.call_detector import CallDetector

            self._call_detector = CallDetector(on_call_detected=self._on_call_detected)
            self._call_detector.start()
        except Exception as exc:
            logger.warning("Failed to start call detector: %s", exc)

    def _on_call_detected(self, source: str) -> None:
        from ..core.state_machine import State

        if self._engine.state != State.IDLE:
            logger.debug("Call detected but engine already active — suppressing notification")
            return
        eng = self._engine
        self._notifier.send(
            call_detected(),
            {
                DEFAULT: lambda token: self._service.open_window(activation_token=token),
                RECORD_HEADPHONES: lambda _token: eng.start_recording("headphones"),
                RECORD_SPEAKER: lambda _token: eng.start_recording("speaker"),
            },
        )


def main() -> int:
    return Daemon().run()
