"""Tests for the notify-send wrapper kept for daemons from earlier versions."""

from meeting_recorder.config.defaults import APP_ID
from meeting_recorder.ui import notifications


def test_notify_send_names_the_desktop_entry(monkeypatch):
    commands = []
    monkeypatch.setattr(notifications.subprocess, "Popen", lambda cmd, **_kw: commands.append(cmd))
    notifications.notify("Meeting Recorded", "body")
    assert f"--hint=string:desktop-entry:{APP_ID}" in commands[0]
    assert commands[0][-2:] == ["Meeting Recorded", "body"]
