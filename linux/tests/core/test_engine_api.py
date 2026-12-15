"""Tests for the Engine D-Bus interface table, its XML and its handler wiring."""

import xml.etree.ElementTree as ET

from meeting_recorder.core.engine_api import (
    ENGINE_IFACE,
    METHODS,
    SIGNALS,
    introspection_xml,
    method_handlers,
)


class FakeEngine:
    def __init__(self, folder=None, summarize_error=None):
        self.calls = []
        self._folder = folder
        self._summarize_error = summarize_error

    def __getattr__(self, name):
        def record(*args):
            self.calls.append((name, args))

        return record

    def job_folder(self, job_id):
        self.calls.append(("job_folder", (job_id,)))
        return self._folder

    def summarize_meeting(self, *paths):
        self.calls.append(("summarize_meeting", paths))
        return self._summarize_error


def _handlers(engine, log=None):
    log = log if log is not None else []
    return method_handlers(
        engine,
        reload_config=lambda: log.append("reload"),
        open_window=lambda: log.append("open"),
        start_install=lambda spec: log.append(("install", spec)),
        get_installs=lambda: "[]",
        quit=lambda: log.append("quit"),
    )


def test_xml_declares_every_method_and_signal():
    root = ET.fromstring(introspection_xml())
    iface = root.find("interface")
    assert iface.get("name") == ENGINE_IFACE
    assert {m.get("name") for m in iface.findall("method")} == set(METHODS)
    assert {s.get("name") for s in iface.findall("signal")} == set(SIGNALS)


def test_xml_argument_types_and_directions_match_table():
    iface = ET.fromstring(introspection_xml()).find("interface")
    for method in iface.findall("method"):
        ins, outs = METHODS[method.get("name")]
        args = method.findall("arg")
        assert "".join(a.get("type") for a in args if a.get("direction") == "in") == ins
        assert "".join(a.get("type") for a in args if a.get("direction") == "out") == outs
    for signal in iface.findall("signal"):
        assert "".join(a.get("type") for a in signal.findall("arg")) == SIGNALS[signal.get("name")]


def test_every_method_has_a_handler():
    assert set(_handlers(FakeEngine())) == set(METHODS)


def test_handlers_route_to_engine():
    engine = FakeEngine()
    h = _handlers(engine)
    h["StartRecording"]("speaker")
    h["CancelSave"]()
    h["Cancel"]()
    h["RetryJob"](7)
    assert engine.calls == [
        ("start_recording", ("speaker",)),
        ("cancel_and_save", ()),
        ("cancel_and_discard", ()),
        ("retry_job", (7,)),
    ]


def test_service_handlers_route_to_callbacks():
    log = []
    h = _handlers(FakeEngine(), log)
    h["ReloadConfig"]()
    h["OpenWindow"]()
    h["StartInstall"]('{"kind": "ollama"}')
    h["Quit"]()
    assert log == ["reload", "open", ("install", '{"kind": "ollama"}'), "quit"]


def test_string_methods_never_return_none():
    h = _handlers(FakeEngine(folder=None, summarize_error=None))
    assert h["JobFolder"](3) == ""
    assert h["SummarizeMeeting"]("a", "t", "n", "label") == ""


def test_string_methods_pass_values_through():
    h = _handlers(FakeEngine(folder="/m/10-00", summarize_error="busy"))
    assert h["JobFolder"](3) == "/m/10-00"
    assert h["SummarizeMeeting"]("a", "t", "n", "label") == "busy"
