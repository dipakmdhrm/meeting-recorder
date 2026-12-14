"""Meeting Explorer — browse, manage, and AI-title recorded meetings."""

from __future__ import annotations

import logging
import subprocess
import threading
from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango

from meeting_recorder.config import settings
from meeting_recorder.config.defaults import TITLE_PROMPT
from meeting_recorder.processing.usage import (
    append_usage,
    read_usage,
    summarize_usage,
    totals_cost_text,
    usage_breakdown_lines,
    with_stage,
)
from meeting_recorder.utils.meeting_format import format_meeting_subtitle
from meeting_recorder.utils.meeting_scanner import (
    Meeting,
    delete_meetings,
    rename_meeting_dir,
    scan_meetings,
    write_metadata,
)

from ..utils.glib_bridge import idle_call
from ..utils.gtk_compat import remove_all_children

logger = logging.getLogger(__name__)


class MeetingExplorer(Gtk.Box):
    """Scrollable meeting list with AI title generation and multi-select delete."""

    def __init__(self, on_summarize=None) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        self._on_summarize_callback = on_summarize
        self._meeting_rows: list[dict] = []  # [{meeting, check, row, ...}, ...]

        # Toolbar
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        toolbar.add_css_class("toolbar")
        toolbar.set_margin_top(12)
        toolbar.set_margin_bottom(8)
        toolbar.set_margin_start(16)
        toolbar.set_margin_end(16)

        self._delete_btn = Gtk.Button(label="Delete Selected")
        self._delete_btn.add_css_class("destructive-action")
        self._delete_btn.set_sensitive(False)
        self._delete_btn.connect("clicked", self._on_delete_clicked)
        toolbar.append(self._delete_btn)

        # Spacer — expands to push the refresh button to the trailing edge.
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        toolbar.append(spacer)

        refresh_btn = Gtk.Button(icon_name="view-refresh-symbolic")
        refresh_btn.set_tooltip_text("Refresh")
        refresh_btn.connect("clicked", lambda *_: self.refresh())
        toolbar.append(refresh_btn)

        self.append(toolbar)

        # Error label (for delete failures etc.)
        self._error_label = Gtk.Label(xalign=0)
        self._error_label.set_wrap(True)
        self._error_label.set_margin_start(16)
        self._error_label.set_margin_end(16)
        self._error_label.set_visible(False)
        self.append(self._error_label)

        # Scrollable meeting list — a libadwaita boxed list, centred via a clamp.
        self._list_box = Gtk.ListBox()
        self._list_box.set_selection_mode(Gtk.SelectionMode.NONE)
        self._list_box.add_css_class("boxed-list")
        self._list_box.set_valign(Gtk.Align.START)

        list_clamp = Adw.Clamp(maximum_size=760)
        list_clamp.set_margin_top(4)
        list_clamp.set_margin_bottom(16)
        list_clamp.set_margin_start(12)
        list_clamp.set_margin_end(12)
        list_clamp.set_child(self._list_box)

        self._scroll = Gtk.ScrolledWindow()
        self._scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroll.set_propagate_natural_height(True)
        self._scroll.set_vexpand(True)
        self._scroll.set_child(list_clamp)
        self.append(self._scroll)

        # Empty state label
        self._empty_label = Gtk.Label(label="No meetings found")
        self._empty_label.set_vexpand(True)
        self._empty_label.set_valign(Gtk.Align.CENTER)
        self._empty_label.set_opacity(0.5)
        self._empty_label.set_visible(False)
        self.append(self._empty_label)

    def refresh(self) -> None:
        """Rescan the output folder and rebuild the meeting list."""
        self._error_label.set_visible(False)

        # Clear existing rows
        remove_all_children(self._list_box)
        self._meeting_rows.clear()

        cfg = settings.load()
        output_folder = cfg.get("output_folder", "~/meetings")
        meetings = scan_meetings(output_folder)

        if not meetings:
            self._empty_label.set_visible(True)
            self._list_box.set_visible(False)
        else:
            self._empty_label.set_visible(False)
            self._list_box.set_visible(True)
            for meeting in meetings:
                self._add_meeting_row(meeting)

        self._update_delete_sensitivity()

    def _add_meeting_row(self, meeting: Meeting) -> None:
        """Add a single meeting row to the list."""
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_margin_top(8)
        row.set_margin_bottom(8)
        row.set_margin_start(12)
        row.set_margin_end(12)

        # Checkbox
        check = Gtk.CheckButton()
        check.connect("toggled", lambda *_: self._update_delete_sensitivity())
        row.append(check)

        # Title area
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        title_box.set_hexpand(True)

        primary = meeting.title or meeting.time_label
        primary_label = Gtk.Label(label=primary, xalign=0)
        primary_label.set_ellipsize(Pango.EllipsizeMode.END)

        # GTK4 removed Gtk.EventBox; attach a click gesture directly to the
        # label for double-click editing (see _add_meeting_row's gesture below).
        title_box.append(primary_label)

        # Secondary line: weekday, date, time, duration, estimated AI cost
        secondary_label = Gtk.Label(xalign=0)
        self._set_subtitle(secondary_label, meeting)
        title_box.append(secondary_label)

        row.append(title_box)

        # AI Title button / status area
        ai_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        ai_box.set_valign(Gtk.Align.CENTER)
        ai_btn = Gtk.Button(icon_name="starred-symbolic")
        ai_btn.add_css_class("flat")
        ai_btn.set_tooltip_text("Generate a title from meeting notes")

        # Build row_data dict before connecting signals that reference it
        row_data = {
            "meeting": meeting,
            "check": check,
            "row": row,
            "primary_label": primary_label,
            "title_box": title_box,
            "secondary_label": secondary_label,
            "ai_box": ai_box,
            "ai_btn": ai_btn,
        }

        # Double-click the title to edit it inline (replaces the GTK3 EventBox
        # "button-press-event" path).
        title_gesture = Gtk.GestureClick()
        title_gesture.connect(
            "pressed",
            lambda gesture, n_press, x, y, rd=row_data: self._on_title_double_click(n_press, rd),
        )
        primary_label.add_controller(title_gesture)

        ai_btn.connect("clicked", lambda *_, rd=row_data: self._on_ai_title_clicked(rd))

        # Show AI button only if notes exist and no title yet
        if meeting.has_notes and meeting.title is None:
            ai_box.append(ai_btn)

        row.append(ai_box)

        # Summarize button — shown when audio exists but no transcript/notes
        if (
            self._on_summarize_callback
            and meeting.has_audio
            and not meeting.has_transcript
            and not meeting.has_notes
        ):
            summarize_btn = Gtk.Button(icon_name="system-run-symbolic")
            summarize_btn.add_css_class("flat")
            summarize_btn.set_valign(Gtk.Align.CENTER)
            summarize_btn.set_tooltip_text("Transcribe and summarize this recording")
            summarize_btn.connect(
                "clicked",
                lambda *_, rd=row_data: self._on_summarize_clicked(rd),
            )
            row.append(summarize_btn)
            row_data["summarize_btn"] = summarize_btn

        # AI usage button — only for meetings with recorded usage
        usage_slot = Gtk.Box()
        usage_slot.set_valign(Gtk.Align.CENTER)
        row.append(usage_slot)
        row_data["usage_slot"] = usage_slot
        self._fill_usage_slot(row_data)

        # Rename button
        rename_btn = Gtk.Button(icon_name="document-edit-symbolic")
        rename_btn.add_css_class("flat")
        rename_btn.set_valign(Gtk.Align.CENTER)
        rename_btn.set_tooltip_text("Rename meeting")
        rename_btn.connect("clicked", lambda *_, rd=row_data: self._on_rename_clicked(rd))
        row.append(rename_btn)

        # Open folder button
        folder_btn = Gtk.Button(icon_name="folder-open-symbolic")
        folder_btn.add_css_class("flat")
        folder_btn.set_valign(Gtk.Align.CENTER)
        folder_btn.set_tooltip_text("Open folder")
        folder_btn.connect("clicked", lambda *_, rd=row_data: self._open_folder(rd))
        row.append(folder_btn)

        # Per-row delete button
        del_btn = Gtk.Button(icon_name="user-trash-symbolic")
        del_btn.add_css_class("flat")
        del_btn.set_valign(Gtk.Align.CENTER)
        del_btn.set_tooltip_text("Delete this meeting")
        del_btn.connect("clicked", lambda *_, rd=row_data: self._on_delete_single(rd))
        row.append(del_btn)

        # Wrap the row in a non-activatable ListBoxRow for the boxed-list look.
        lb_row = Gtk.ListBoxRow()
        lb_row.set_activatable(False)
        lb_row.set_child(row)
        row_data["row"] = lb_row

        self._meeting_rows.append(row_data)
        self._list_box.append(lb_row)

    def _update_delete_sensitivity(self) -> None:
        selected = any(rd["check"].get_active() for rd in self._meeting_rows)
        self._delete_btn.set_sensitive(selected)

    def _on_delete_single(self, row_data: dict) -> None:
        """Delete a single meeting via its row trash button."""
        self._confirm_and_delete([row_data])

    def _open_folder(self, row_data: dict) -> None:
        path = str(row_data["meeting"].path)
        try:
            subprocess.Popen(["xdg-open", path])
        except Exception:
            pass

    # -- Inline title editing --------------------------------------------------

    def _on_rename_clicked(self, row_data: dict) -> None:
        """Handle the 'Rename' button click."""
        self._start_inline_edit(row_data)

    def _start_inline_edit(self, row_data: dict) -> None:
        """Replace the title label with an editable entry."""
        meeting = row_data["meeting"]
        title_box = row_data["title_box"]
        primary_label = row_data["primary_label"]

        # If already editing, do nothing
        if not primary_label.get_visible():
            return

        # Save scroll position — grab_focus() on a newly added widget
        # causes the ScrolledWindow to jump to the top before layout is done.
        vadj = self._scroll.get_vadjustment()
        saved_scroll = vadj.get_value()

        # Hide the label and prepend an Entry at the top of the title box.
        primary_label.set_visible(False)

        entry = Gtk.Entry()
        entry.set_text(meeting.title or meeting.time_label)
        entry.set_hexpand(True)
        title_box.prepend(entry)
        entry.grab_focus()
        entry.select_region(0, -1)

        # Restore scroll position after layout settles
        GLib.idle_add(lambda: vadj.set_value(saved_scroll))

        # GTK4 event controllers can't be cleanly disconnected mid-callback
        # (unlike GTK3 signal ids), so a guard flag prevents the focus-leave and
        # activate/Escape paths from both tearing down the entry.
        committing = {"done": False}

        def _commit(*_):
            if committing["done"]:
                return
            committing["done"] = True
            new_title = entry.get_text().strip()
            title_box.remove(entry)
            primary_label.set_visible(True)

            if not new_title or new_title == (meeting.title or meeting.time_label):
                return  # no change

            # Rename in background
            def _bg():
                try:
                    write_metadata(
                        meeting.path,
                        {
                            "title": new_title,
                        },
                    )
                    new_path = rename_meeting_dir(meeting, new_title)
                    meeting.path = new_path
                    meeting.title = new_title
                    meeting.time_label = new_path.name
                    idle_call(_update_label, new_title)
                except Exception as exc:
                    logger.warning("Inline rename failed: %s", exc)
                    idle_call(_update_label, None)

            def _update_label(title):
                if title:
                    primary_label.set_text(title)

            threading.Thread(target=_bg, daemon=True).start()

        def _cancel(*_):
            if committing["done"]:
                return
            committing["done"] = True
            title_box.remove(entry)
            primary_label.set_visible(True)

        def _on_key_pressed(controller, keyval, keycode, state):
            if keyval == Gdk.KEY_Escape:
                _cancel()
                return True
            return False

        entry.connect("activate", _commit)
        key_ctl = Gtk.EventControllerKey()
        key_ctl.connect("key-pressed", _on_key_pressed)
        entry.add_controller(key_ctl)
        focus_ctl = Gtk.EventControllerFocus()
        focus_ctl.connect("leave", _commit)
        entry.add_controller(focus_ctl)

    def _on_title_double_click(self, n_press: int, row_data: dict) -> None:
        """On double-click, start the inline editing process."""
        if n_press != 2:
            return
        self._start_inline_edit(row_data)

    # -- Summarize -------------------------------------------------------------

    def _on_summarize_clicked(self, row_data: dict) -> None:
        """Disable the button and delegate to the main window callback."""
        btn = row_data.get("summarize_btn")
        if btn:
            btn.set_sensitive(False)
        if self._on_summarize_callback:
            self._on_summarize_callback(row_data["meeting"])

    # -- Delete ----------------------------------------------------------------

    def _on_delete_clicked(self, *_) -> None:
        selected = [rd for rd in self._meeting_rows if rd["check"].get_active()]
        if not selected:
            return
        self._confirm_and_delete(selected)

    def _confirm_and_delete(self, rows: list[dict]) -> None:
        count = len(rows)
        # GTK4 has no blocking dialog; Gtk.AlertDialog.choose() is async, so the
        # delete proceeds in the _on_choice callback below.
        alert = Gtk.AlertDialog()
        alert.set_modal(True)
        alert.set_message(f"Delete {count} meeting{'s' if count != 1 else ''}?")
        alert.set_detail("This cannot be undone.")
        alert.set_buttons(["Cancel", "Delete"])
        alert.set_cancel_button(0)
        alert.set_default_button(0)

        def _on_choice(dlg, result):
            try:
                idx = dlg.choose_finish(result)
            except GLib.Error:
                return  # dismissed
            if idx != 1:
                return  # Cancel

            meetings_to_delete = [rd["meeting"] for rd in rows]

            def _bg():
                cfg = settings.load()
                output_folder = cfg.get("output_folder", "~/meetings")
                succeeded, failures = delete_meetings(meetings_to_delete, output_folder)
                idle_call(_done, succeeded, failures, rows)

            def _done(succeeded, failures, rows):
                succeeded_paths = {m.path for m in succeeded}
                for rd in rows:
                    if rd["meeting"].path in succeeded_paths:
                        self._list_box.remove(rd["row"])
                        self._meeting_rows.remove(rd)
                if failures:
                    msgs = [f"{m.time_label}: {err}" for m, err in failures]
                    escaped = GLib.markup_escape_text("; ".join(msgs))
                    self._error_label.set_markup(
                        f'<span foreground="red">Failed to delete: {escaped}</span>'
                    )
                    self._error_label.set_visible(True)
                self._update_delete_sensitivity()
                if not self._meeting_rows:
                    self._empty_label.set_visible(True)
                    self._list_box.set_visible(False)

            threading.Thread(target=_bg, daemon=True).start()

        alert.choose(self.get_root(), None, _on_choice)

    # -- AI Title Generation ---------------------------------------------------

    def _on_ai_title_clicked(self, row_data: dict) -> None:
        meeting = row_data["meeting"]
        ai_box = row_data["ai_box"]

        # Replace AI button with spinner
        remove_all_children(ai_box)
        spinner = Gtk.Spinner()
        spinner.start()
        ai_box.append(spinner)

        def _bg():
            try:
                notes_path = meeting.path / "notes.md"
                if not notes_path.exists():
                    raise RuntimeError("notes.md not found")

                notes_text = notes_path.read_text(encoding="utf-8")
                cfg = settings.load()

                service = cfg.get("summarization_service", "gemini")
                if service == "gemini" and not cfg.get("gemini_api_key"):
                    raise RuntimeError("Gemini API key is not configured. Please open Settings.")

                # Construct provider directly with title prompt. The call's usage is
                # appended to this meeting's usage.json before the folder is renamed.
                meeting_dir = meeting.path
                provider = self._build_title_provider(
                    cfg,
                    on_usage=with_stage(lambda record: append_usage(meeting_dir, record), "title"),
                )
                title = provider.summarize(notes_text)

                # Clean up the title
                title = title.strip().strip('"').strip("'").strip()
                if not title:
                    raise RuntimeError("LLM returned empty title")

                # Write metadata BEFORE rename (path must still be valid)
                write_metadata(
                    meeting.path,
                    {
                        "title": title,
                        "generated_at": datetime.now().isoformat(),
                    },
                )

                # Rename folder on disk
                new_path = rename_meeting_dir(meeting, title)
                meeting.path = new_path
                meeting.title = title
                meeting.time_label = new_path.name

                idle_call(_done, title, None)

            except Exception as exc:
                idle_call(_done, None, str(exc))

        def _done(title, error):
            remove_all_children(ai_box)

            if title:
                row_data["primary_label"].set_text(title)
                # The title call was just recorded; show the updated cost.
                meeting.usage_totals = summarize_usage(read_usage(meeting.path))
                self._set_subtitle(row_data["secondary_label"], meeting)
                self._fill_usage_slot(row_data)
            else:
                # Show error and restore AI button
                escaped = GLib.markup_escape_text(error or "Unknown error")
                row_data["secondary_label"].set_markup(
                    f'<span size="small" foreground="red">{escaped}</span>'
                )
                ai_box.append(row_data["ai_btn"])

        threading.Thread(target=_bg, daemon=True).start()

    # -- AI usage --------------------------------------------------------------

    @staticmethod
    def _set_subtitle(label: Gtk.Label, meeting: Meeting) -> None:
        text = format_meeting_subtitle(
            meeting.date, meeting.duration_seconds, totals_cost_text(meeting.usage_totals)
        )
        label.set_markup(
            f'<span size="small" foreground="gray">{GLib.markup_escape_text(text)}</span>'
        )

    def _fill_usage_slot(self, row_data: dict) -> None:
        slot = row_data["usage_slot"]
        remove_all_children(slot)
        if row_data["meeting"].usage_totals is None:
            return
        btn = Gtk.Button(icon_name="dialog-information-symbolic")
        btn.add_css_class("flat")
        btn.set_tooltip_text("AI usage and estimated cost")
        btn.connect("clicked", lambda b, rd=row_data: self._show_usage_popover(b, rd["meeting"]))
        slot.append(btn)

    @staticmethod
    def _show_usage_popover(button: Gtk.Button, meeting: Meeting) -> None:
        """List every recorded AI call for the meeting, read fresh from usage.json."""
        records = read_usage(meeting.path)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        for margin in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{margin}")(10)

        heading = Gtk.Label(xalign=0)
        heading.set_markup("<b>AI usage</b>")
        box.append(heading)

        lines = usage_breakdown_lines(records) or ["No AI usage recorded."]
        calls = Gtk.Label(label="\n".join(lines), xalign=0)
        calls.add_css_class("monospace")
        calls.set_selectable(True)
        box.append(calls)

        totals = summarize_usage(records)
        if totals is not None:
            total = Gtk.Label(xalign=0)
            total.set_markup(
                f"<b>Total:</b> {GLib.markup_escape_text(totals_cost_text(totals))}"
                f" across {totals.calls} call{'s' if totals.calls != 1 else ''}"
            )
            box.append(total)

        note = Gtk.Label(
            label=(
                "Estimated at paid-tier list prices; free-tier usage costs nothing. "
                "Only calls made since usage tracking was added are listed."
            ),
            xalign=0,
            wrap=True,
            max_width_chars=60,
        )
        note.add_css_class("dim-label")
        note.add_css_class("caption")
        box.append(note)

        popover = Gtk.Popover()
        popover.set_child(box)
        popover.set_parent(button)
        popover.connect("closed", lambda p: p.unparent())
        popover.popup()

    @staticmethod
    def _build_title_provider(config: dict, on_usage=None):
        """Construct a summarization provider with the title-generation prompt."""
        from meeting_recorder.processing.summarization import create_summarization_provider

        return create_summarization_provider(
            {
                **config,
                "summarization_prompt": config.get("title_prompt") or TITLE_PROMPT,
            },
            on_usage=on_usage,
        )
