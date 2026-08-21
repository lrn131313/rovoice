"""Pick a past Claude Code conversation to resume, or start a new one.

Kept out of app.py, which already carries the recording pipeline, the session
list and the delivery path.

The scan runs on a worker thread. Reading the tail of every transcript takes
about 70ms for the 342 on this machine, which is quick but not free, and the
window this dialog belongs to has already been frozen once by work done on the
GTK main loop.

Conversations that are running right now are listed but cannot be chosen:
they already appear in the main window, and resuming one in a second tab puts
two processes on the same transcript.
"""

from __future__ import annotations

import os
import threading

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

import history  # noqa: E402

NEW = "new"
RESUME = "resume"


class ConversationPicker(Gtk.Dialog):
    """Every past conversation, grouped by project, newest first.

    On close, `result` is None, ("new",), or ("resume", cwd, session_id).
    """

    def __init__(self, parent, live_ids: set[str], cache: dict):
        super().__init__(title="Conversations", transient_for=parent,
                         modal=True)
        self.set_default_size(580, 560)
        self.get_style_context().add_class("rovoice")
        self.result: tuple | None = None
        self._live_ids = live_ids
        self._cache = cache
        self._groups: list = []
        self._query = ""
        self._group_hits: dict[str, int] = {}

        box = self.get_content_area()
        box.set_spacing(0)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search conversations and folders")
        self.search.get_style_context().add_class("convsearch")
        self.search.connect("search-changed", self._on_search)
        holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        holder.set_border_width(12)
        holder.pack_start(self.search, False, False, 0)
        box.pack_start(holder, False, False, 0)

        self.listbox = Gtk.ListBox()
        self.listbox.get_style_context().add_class("sessions")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_filter_func(self._visible)
        self.listbox.connect("row-selected", self._on_row_selected)
        self.listbox.connect("row-activated", self._on_row_activated)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_overlay_scrolling(False)
        scroller.add(self.listbox)
        scroller.set_margin_start(12)
        scroller.set_margin_end(12)
        box.pack_start(scroller, True, True, 0)

        self.status = Gtk.Label(label="Reading conversations…", xalign=0)
        self.status.get_style_context().add_class("session-meta")
        self.status.set_margin_start(14)
        self.status.set_margin_top(8)
        self.status.set_margin_bottom(4)
        box.pack_start(self.status, False, False, 0)

        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.new_button = self.add_button("New session…",
                                          Gtk.ResponseType.ACCEPT)
        self.resume_button = self.add_button("Resume", Gtk.ResponseType.OK)
        self.resume_button.get_style_context().add_class("suggested-action")
        self.resume_button.set_sensitive(False)
        self.set_default_response(Gtk.ResponseType.OK)

        self.connect("response", self._on_response)
        self.show_all()
        threading.Thread(target=self._scan, daemon=True).start()

    # --------------------------------------------------------------- loading

    def _scan(self) -> None:
        found = history.conversations(live_ids=self._live_ids,
                                      cache=self._cache)
        GLib.idle_add(self._loaded, history.group_by_project(found), len(found))

    def _loaded(self, groups: list, total: int) -> bool:
        self._groups = groups
        for group in groups:
            self.listbox.add(self._heading(group))
            for conversation in group.conversations:
                self.listbox.add(self._row(conversation))
        self.listbox.show_all()
        if total:
            self.status.set_text(
                f"{total} conversation{'s' if total != 1 else ''} "
                f"in {len(groups)} project{'s' if len(groups) != 1 else ''}")
        else:
            self.status.set_text("No earlier conversations found")
        return False

    # ------------------------------------------------------------------ rows

    def _heading(self, group) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.conversation = None
        row.group_cwd = group.cwd
        row.get_style_context().add_class("heading")
        row.set_selectable(False)
        row.set_activatable(False)

        line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name = Gtk.Label(label=group.label.upper(), xalign=0)
        name.get_style_context().add_class("group-head")
        count = Gtk.Label(label=str(len(group.conversations)), xalign=0)
        count.get_style_context().add_class("group-count")
        # Two projects can share a folder name, so the path settles which is
        # which without making it compete with the name for attention.
        path = Gtk.Label(label=self._short_path(group.cwd), xalign=1)
        path.get_style_context().add_class("group-path")
        path.set_ellipsize(Pango.EllipsizeMode.START)
        line.pack_start(name, False, False, 0)
        line.pack_start(count, False, False, 0)
        line.pack_end(path, False, False, 0)
        row.add(line)
        return row

    @staticmethod
    def _short_path(path: str) -> str:
        home = os.path.expanduser("~")
        return "~" + path[len(home):] if path.startswith(home) else path

    def _row(self, conversation) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.conversation = conversation
        row.group_cwd = conversation.cwd

        line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        title = Gtk.Label(label=conversation.title, xalign=0)
        title.get_style_context().add_class("session-name")
        title.set_ellipsize(Pango.EllipsizeMode.END)
        title.set_max_width_chars(48)
        line.pack_start(title, True, True, 0)

        if conversation.live:
            badge = Gtk.Label(label="OPEN", xalign=1)
            badge.get_style_context().add_class("badge-shell")
            line.pack_end(badge, False, False, 0)
            # Already running: listed so it is accounted for, not offered.
            row.set_selectable(False)
            row.set_activatable(False)
            title.get_style_context().add_class("dimmed")
        else:
            when = Gtk.Label(label=history.relative_time(conversation.modified),
                             xalign=1)
            when.get_style_context().add_class("session-meta")
            line.pack_end(when, False, False, 0)

        row.add(line)
        return row

    # ------------------------------------------------------------ filtering

    def _on_search(self, entry) -> None:
        self._query = entry.get_text().strip()
        self._group_hits = {}
        for group in self._groups:
            self._group_hits[group.cwd] = sum(
                1 for c in group.conversations
                if history.matches(c, self._query))
        self.listbox.invalidate_filter()

    def _visible(self, row) -> bool:
        if not self._query:
            return True
        if row.conversation is None:
            # A heading survives only while something under it does.
            return self._group_hits.get(row.group_cwd, 0) > 0
        return history.matches(row.conversation, self._query)

    # ------------------------------------------------------------- choosing

    def _on_row_selected(self, _listbox, row) -> None:
        chosen = row is not None and getattr(row, "conversation", None)
        self.resume_button.set_sensitive(bool(chosen))

    def _on_row_activated(self, _listbox, row) -> None:
        if getattr(row, "conversation", None) is not None:
            self.response(Gtk.ResponseType.OK)

    def _on_response(self, _dialog, response: int) -> None:
        if response == Gtk.ResponseType.ACCEPT:
            self.result = (NEW,)
            return
        if response != Gtk.ResponseType.OK:
            return
        row = self.listbox.get_selected_row()
        conversation = getattr(row, "conversation", None) if row else None
        if conversation is not None:
            self.result = (RESUME, conversation.cwd, conversation.session_id)
