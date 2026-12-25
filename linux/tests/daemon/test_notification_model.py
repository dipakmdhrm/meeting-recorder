"""Tests for the daemon's notification policy: content, Notify arguments, action routing."""

from meeting_recorder.daemon.notification_model import (
    DEFAULT,
    OPEN_FOLDER,
    OPEN_LIBRARY,
    OPEN_NOTES,
    RECORD_HEADPHONES,
    RECORD_SPEAKER,
    ActionRegistry,
    Notification,
    call_detected,
    notify_params,
    processing_complete,
    recordings_recovered,
)


def _params(note, markup=True):
    return notify_params(
        note, app_name="Meeting Recorder", app_id="io.example.App", icon="icon", markup=markup
    )


class TestNotifyParams:
    def test_desktop_entry_hint_names_the_app(self):
        # Without it GNOME Shell can't group the notifications under the app.
        hints = _params(Notification("s"))[6]
        assert hints["desktop-entry"] == ("s", "io.example.App")

    def test_new_notification_with_server_default_timeout(self):
        app_name, replaces_id, icon, summary, _body, _actions, _hints, timeout = _params(
            Notification("Hello")
        )
        assert (app_name, replaces_id, icon, summary, timeout) == (
            "Meeting Recorder",
            0,
            "icon",
            "Hello",
            -1,
        )

    def test_actions_are_flattened_key_label_pairs(self):
        note = Notification("s", actions=((DEFAULT, "Open"), ("x", "Do X")))
        assert _params(note)[5] == [DEFAULT, "Open", "x", "Do X"]

    def test_body_is_escaped_for_markup_servers(self):
        note = Notification("s", body="/m/Q&A <draft>/notes.md")
        assert _params(note)[4] == "/m/Q&amp;A &lt;draft&gt;/notes.md"

    def test_body_is_left_alone_without_markup(self):
        note = Notification("s", body="/m/Q&A/notes.md")
        assert _params(note, markup=False)[4] == "/m/Q&A/notes.md"


class TestNotifications:
    def test_call_detected_offers_both_recording_modes(self):
        keys = [key for key, _label in call_detected().actions]
        assert keys == [DEFAULT, RECORD_HEADPHONES, RECORD_SPEAKER]

    def test_recovered_lists_folders_and_opens_the_library(self):
        note = recordings_recovered(["2026-01-01_10-00", "2026-01-02_09-30"])
        assert note.body.splitlines()[:2] == ["2026-01-01_10-00", "2026-01-02_09-30"]
        assert [key for key, _label in note.actions] == [DEFAULT, OPEN_LIBRARY]

    def test_complete_opens_notes_and_folder(self, tmp_path):
        transcript, notes = tmp_path / "transcript.md", tmp_path / "notes.md"
        transcript.write_text("t")
        notes.write_text("n")
        note = processing_complete(transcript, notes)
        assert note.body == f"{transcript}\n{notes}"
        assert [key for key, _label in note.actions] == [DEFAULT, OPEN_NOTES, OPEN_FOLDER]
        assert note.open_paths == {DEFAULT: notes, OPEN_NOTES: notes, OPEN_FOLDER: tmp_path}

    def test_complete_without_notes_opens_the_transcript(self, tmp_path):
        transcript = tmp_path / "transcript.md"
        transcript.write_text("t")
        note = processing_complete(transcript, tmp_path / "notes.md")
        assert [key for key, _label in note.actions] == [DEFAULT, OPEN_FOLDER]
        assert note.open_paths[DEFAULT] == transcript

    def test_complete_with_nothing_on_disk_has_no_actions(self, tmp_path):
        note = processing_complete(tmp_path / "gone" / "transcript.md", None)
        assert note.actions == ()
        assert note.open_paths == {}

    def test_complete_without_paths_says_so(self):
        assert processing_complete(None, None).body == "Processing complete."


class TestActionRegistry:
    def test_invokes_the_handler_with_its_activation_token(self):
        calls = []
        reg = ActionRegistry()
        reg.add(7, {"go": calls.append})
        reg.set_token(7, "tok")
        assert reg.invoke(7, "go") is True
        assert calls == ["tok"]

    def test_token_defaults_to_empty_and_is_used_once(self):
        calls = []
        reg = ActionRegistry()
        reg.add(7, {"go": calls.append})
        reg.set_token(7, "tok")
        reg.invoke(7, "go")
        reg.invoke(7, "go")
        assert calls == ["tok", ""]

    def test_other_apps_notifications_are_ignored(self):
        reg = ActionRegistry()
        reg.add(7, {"go": lambda _t: None})
        reg.set_token(99, "tok")
        assert reg.invoke(99, "go") is False
        assert reg.invoke(7, "unknown") is False

    def test_closed_notification_is_forgotten(self):
        calls = []
        reg = ActionRegistry()
        reg.add(7, {"go": calls.append})
        reg.forget(7)
        assert reg.invoke(7, "go") is False
        assert calls == []

    def test_notification_without_handlers_is_not_tracked(self):
        reg = ActionRegistry()
        reg.add(7, {})
        assert len(reg) == 0

    def test_oldest_notifications_are_dropped_past_the_limit(self):
        reg = ActionRegistry(limit=2)
        for nid in (1, 2, 3):
            reg.add(nid, {"go": lambda _t: None})
        assert len(reg) == 2
        assert reg.invoke(1, "go") is False
        assert reg.invoke(3, "go") is True
