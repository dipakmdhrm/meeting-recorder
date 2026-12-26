"""
The daemon's Engine D-Bus interface, defined once.

``METHODS`` and ``SIGNALS`` are the single list of what crosses the
daemon/window boundary: the daemon generates its introspection XML from them
and dispatches through ``method_handlers``; the window's ``EngineProxy`` builds
its call bodies from the same signatures. Adding a method means one entry here
and one handler, nothing else.

Pure and GTK-free, so the table, the XML and the handler wiring are unit-tested.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from xml.sax.saxutils import quoteattr

from ..config.defaults import APP_ID

ENGINE_NAME = APP_ID
ENGINE_PATH = "/" + APP_ID.replace(".", "/")
ENGINE_IFACE = APP_ID + ".Engine"

# method -> (argument signature, return signature); "" means none.
METHODS: dict[str, tuple[str, str]] = {
    "StartRecording": ("s", ""),
    "SetTitle": ("s", ""),
    "Pause": ("", ""),
    "Resume": ("", ""),
    "Stop": ("", ""),
    "CancelCountdown": ("", ""),
    "CancelSave": ("", ""),
    "Cancel": ("", ""),
    "ImportExisting": ("ssss", ""),
    "SummarizeMeeting": ("ssss", "s"),
    "CancelJob": ("i", ""),
    "RetryJob": ("i", ""),
    "DismissJob": ("i", ""),
    "JobFolder": ("i", "s"),
    "OutputFolder": ("", "s"),
    "ReloadConfig": ("", ""),
    "OpenWindow": ("", ""),
    "GetSnapshot": ("", "s"),
    "StartInstall": ("s", ""),
    "GetInstalls": ("", "s"),
    "Quit": ("", ""),
}

# signal -> argument signature
SIGNALS: dict[str, str] = {
    "SnapshotChanged": "s",
    "Error": "s",
    "Output": "s",
    "OpenUseExisting": "",
    "PresentWindow": "",
    # Show the Library page (a window from before this signal ignores it).
    "ShowLibrary": "",
    "InstallProgress": "ss",
    "InstallFinished": "sbs",
}


def _args(sig: str, direction: str | None) -> str:
    dir_attr = f" direction={quoteattr(direction)}" if direction else ""
    return "".join(f'<arg name="a{i}" type="{t}"{dir_attr}/>' for i, t in enumerate(sig))


def introspection_xml() -> str:
    """The interface's introspection XML, generated from METHODS and SIGNALS."""
    methods = "".join(
        f'<method name="{name}">{_args(ins, "in")}{_args(outs, "out")}</method>'
        for name, (ins, outs) in METHODS.items()
    )
    signals = "".join(
        f'<signal name="{name}">{_args(sig, None)}</signal>' for name, sig in SIGNALS.items()
    )
    return f'<node><interface name="{ENGINE_IFACE}">{methods}{signals}</interface></node>'


def method_handlers(
    engine: Any,
    *,
    reload_config: Callable[[], None],
    open_window: Callable[[], None],
    start_install: Callable[[str], None],
    get_installs: Callable[[], str],
    quit: Callable[[], None],
) -> dict[str, Callable[..., Any]]:
    """Map every method in METHODS to the callable that serves it."""
    return {
        "StartRecording": engine.start_recording,
        "SetTitle": engine.set_title,
        "Pause": engine.pause,
        "Resume": engine.resume,
        "Stop": engine.stop,
        "CancelCountdown": engine.cancel_countdown,
        "CancelSave": engine.cancel_and_save,
        "Cancel": engine.cancel_and_discard,
        "ImportExisting": engine.import_existing,
        "SummarizeMeeting": lambda *paths: engine.summarize_meeting(*paths) or "",
        "CancelJob": engine.cancel_job,
        "RetryJob": engine.retry_job,
        "DismissJob": engine.dismiss_job,
        "JobFolder": lambda job_id: engine.job_folder(job_id) or "",
        "OutputFolder": engine.output_folder,
        "ReloadConfig": reload_config,
        "OpenWindow": open_window,
        "GetSnapshot": engine.snapshot_json,
        "StartInstall": start_install,
        "GetInstalls": get_installs,
        "Quit": quit,
    }
