"""Pick a past Claude Code conversation to resume, or start a new one.

Kept out of app.py, which already carries the recording pipeline, the session
list and the delivery path.

Two ways in, because they answer different questions. "All" is for "where was
I working recently" — every conversation, grouped by project, newest first.
"Folders" is for "what did I do in this project" — an ordinary folder browser
with the conversations of whichever folder is highlighted.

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
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

import history  # noqa: E402

NEW = "new"
RESUME = "resume"

NEW_WINDOW = "__new_window__"

ALL_VIEW = "all"
FOLDER_VIEW = "folders"


class ConversationPicker(Gtk.Dialog):
    """Every past conversation, by recency or by folder.

    On close, `result` is None, ("new", folder_or_None, wid_or_None), or
    ("resume", cwd, session_id, wid_or_None). A wid of None means the session
    should open in a terminal window of its own.
    """

    def __init__(self, parent, live_ids: set[str], cache: dict,
                 shortcuts: list[str] | None = None,
                 start_folder: str | None = None,
                 windows: list[tuple[str, str]] | None = None,
                 current_wid: str | None = None):
        super().__init__(title="Conversations", transient_for=parent,
                         modal=True)
        self.set_default_size(600, 640)
        self.get_style_context().add_class("rovoice")
        self.result: tuple | None = None
        self._live_ids = live_ids
        self._cache = cache
        self._all: list = []
        self._groups: list = []
        self._query = ""
        self._group_hits: dict[str, int] = {}
        self._view = ALL_VIEW

        box = self.get_content_area()
        box.set_spacing(0)
        box.pack_start(self._build_header(), False, False, 0)

        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.stack.add_named(self._build_all_view(), ALL_VIEW)
        self.stack.add_named(self._build_folder_view(shortcuts, start_folder),
                             FOLDER_VIEW)
        box.pack_start(self.stack, True, True, 0)

        foot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        foot.set_margin_start(14)
        foot.set_margin_end(14)
        foot.set_margin_top(8)
        foot.set_margin_bottom(4)

        self.status = Gtk.Label(label="Reading conversations...", xalign=0)
        self.status.get_style_context().add_class("session-meta")
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        foot.pack_start(self.status, True, True, 0)

        where = Gtk.Label(label="Open in", xalign=1)
        where.get_style_context().add_class("session-meta")
        foot.pack_start(where, False, False, 0)
        foot.pack_start(self._build_targets(windows, current_wid),
                        False, False, 0)
        box.pack_start(foot, False, False, 0)

        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.new_button = self.add_button("New session...",
                                          Gtk.ResponseType.ACCEPT)
        self.resume_button = self.add_button("Resume", Gtk.ResponseType.OK)
        self.resume_button.get_style_context().add_class("suggested-action")
        self.resume_button.set_sensitive(False)
        self.set_default_response(Gtk.ResponseType.OK)

        self.connect("response", self._on_response)
        self.show_all()
        self.stack.set_visible_child_name(ALL_VIEW)
        threading.Thread(target=self._scan, daemon=True).start()

    # ---------------------------------------------------------------- layout

    def _build_header(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bar.set_border_width(12)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text("Search conversations and folders")
        self.search.get_style_context().add_class("convsearch")
        self.search.connect("search-changed", self._on_search)
        bar.pack_start(self.search, True, True, 0)

        toggle = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        toggle.get_style_context().add_class("langtoggle")
        toggle.set_valign(Gtk.Align.CENTER)
        self._view_buttons: dict[str, Gtk.ToggleButton] = {}
        for name, label in ((ALL_VIEW, "All"), (FOLDER_VIEW, "Folders")):
            button = Gtk.ToggleButton(label=label)
            button.get_style_context().add_class("langbtn")
            button.set_active(name == ALL_VIEW)
            button.connect("toggled", self._on_view_toggled, name)
            toggle.pack_start(button, False, False, 0)
            self._view_buttons[name] = button
        # Packed at the end so it keeps its place when the search box is
        # hidden in the folder view instead of sliding to the left.
        bar.pack_end(toggle, False, False, 0)
        return bar

    def _build_targets(self, windows, current_wid) -> Gtk.Widget:
        """Which terminal the session should open in.

        A window of its own is the last entry rather than the first: attaching
        to a terminal that is already open is the ordinary case, and it is
        also the only one that keeps related sessions together in one window.
        """
        self.targets = Gtk.ComboBoxText()
        self.targets.get_style_context().add_class("targets")
        for wid, label in windows or []:
            self.targets.append(wid, label)
        self.targets.append(NEW_WINDOW, "New window")
        if current_wid and any(w == current_wid for w, _ in windows or []):
            self.targets.set_active_id(current_wid)
        else:
            self.targets.set_active(0)
        return self.targets

    def _target(self) -> str | None:
        """The chosen window id, or None to open a window of its own."""
        chosen = self.targets.get_active_id()
        return None if chosen in (None, NEW_WINDOW) else chosen

    def _list(self) -> Gtk.ListBox:
        listbox = Gtk.ListBox()
        listbox.get_style_context().add_class("sessions")
        listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        listbox.connect("row-selected", self._on_row_selected)
        listbox.connect("button-press-event", self._on_click)
        return listbox

    def _scroller(self, child) -> Gtk.ScrolledWindow:
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_overlay_scrolling(False)
        scroller.add(child)
        scroller.set_margin_start(12)
        scroller.set_margin_end(12)
        return scroller

    def _build_all_view(self) -> Gtk.Widget:
        self.all_list = self._list()
        self.all_list.set_filter_func(self._visible)
        return self._scroller(self.all_list)

    def _build_folder_view(self, shortcuts, start_folder) -> Gtk.Widget:
        self.chooser = Gtk.FileChooserWidget(
            action=Gtk.FileChooserAction.SELECT_FOLDER)
        # Folder mode still lists files, which buries the folders being
        # chosen. A mime-type filter leaves only directories.
        only_folders = Gtk.FileFilter()
        only_folders.set_name("Folders")
        only_folders.add_custom(
            Gtk.FileFilterFlags.MIME_TYPE,
            lambda info: info.mime_type == "inode/directory")
        self.chooser.set_filter(only_folders)
        for path in shortcuts or []:
            try:
                self.chooser.add_shortcut_folder(path)
            except GLib.Error:
                pass  # already a shortcut, or gone since it was recorded
        start = start_folder or os.path.expanduser("~/Projects")
        if os.path.isdir(start):
            self.chooser.set_current_folder(start)
        self.chooser.connect("current-folder-changed", self._on_folder_changed)
        self.chooser.connect("selection-changed", self._on_folder_changed)

        self.folder_list = self._list()
        self.folder_hint = Gtk.Label(
            label="Pick a folder to see its conversations", xalign=0)
        self.folder_hint.get_style_context().add_class("session-meta")
        self.folder_hint.set_margin_start(14)
        self.folder_hint.set_margin_top(6)

        below = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        below.pack_start(self.folder_hint, False, False, 0)
        below.pack_start(self._scroller(self.folder_list), True, True, 0)

        split = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL)
        split.pack1(self.chooser, True, False)
        split.pack2(below, True, False)
        split.set_position(340)
        return split

    # --------------------------------------------------------------- loading

    def _scan(self) -> None:
        found = history.conversations(live_ids=self._live_ids,
                                      cache=self._cache)
        GLib.idle_add(self._loaded, found)

    def _loaded(self, found: list) -> bool:
        self._all = found
        self._groups = history.group_by_project(found)
        for group in self._groups:
            self.all_list.add(self._heading(group))
            for conversation in group.conversations:
                self.all_list.add(self._row(conversation))
        self.all_list.show_all()
        self._on_folder_changed(self.chooser)
        self._report()
        return False

    def _report(self) -> None:
        if self._view == FOLDER_VIEW:
            shown = len(self.folder_list.get_children())
            folder = self._chosen_folder()
            where = self._short_path(folder) if folder else "here"
            self.status.set_text(
                f"{shown} conversation{'s' if shown != 1 else ''} in {where}"
                if shown else f"No conversations in {where}")
            return
        total, projects = len(self._all), len(self._groups)
        self.status.set_text(
            f"{total} conversation{'s' if total != 1 else ''} "
            f"in {projects} project{'s' if projects != 1 else ''}"
            if total else "No earlier conversations found")

    # ------------------------------------------------------------------ rows

    @staticmethod
    def _short_path(path: str) -> str:
        home = os.path.expanduser("~")
        return "~" + path[len(home):] if path.startswith(home) else path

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

    def _row(self, conversation, show_folder: str | None = None) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.conversation = conversation
        row.group_cwd = conversation.cwd

        stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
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
            # Selectable, but not activatable: a single click must choose the
            # row, not act on it and close the dialog.
            row.set_activatable(False)
        stack.pack_start(line, False, False, 0)

        if show_folder:
            # Only when the row came from a folder below the one being
            # browsed, so the conversation is not mistaken for one belonging
            # to the folder on screen.
            where = Gtk.Label(label=show_folder, xalign=0)
            where.get_style_context().add_class("group-path")
            where.set_ellipsize(Pango.EllipsizeMode.START)
            stack.pack_start(where, False, False, 0)

        row.add(stack)
        return row

    # ------------------------------------------------------------ filtering

    def _on_search(self, entry) -> None:
        self._query = entry.get_text().strip()
        self._group_hits = {
            group.cwd: sum(1 for c in group.conversations
                           if history.matches(c, self._query))
            for group in self._groups
        }
        self.all_list.invalidate_filter()

    def _visible(self, row) -> bool:
        if not self._query:
            return True
        if row.conversation is None:
            # A heading survives only while something under it does.
            return self._group_hits.get(row.group_cwd, 0) > 0
        return history.matches(row.conversation, self._query)

    # --------------------------------------------------------------- folders

    def _on_folder_changed(self, _chooser) -> None:
        folder = self._chosen_folder()
        for child in self.folder_list.get_children():
            self.folder_list.remove(child)
        if not folder or not self._all:
            return

        found = history.folder_conversations(self._all, folder)
        target = os.path.realpath(folder)
        for conversation in found:
            elsewhere = os.path.realpath(conversation.cwd) != target
            self.folder_list.add(self._row(
                conversation,
                self._short_path(conversation.cwd) if elsewhere else None))
        self.folder_list.show_all()

        short = self._short_path(folder)
        if not found:
            hint = f"No conversations in {short}"
        elif any(os.path.realpath(c.cwd) == target for c in found):
            hint = f"In {short}"
        else:
            hint = f"Nothing in {short} itself, showing what is inside it"
        self.folder_hint.set_text(hint)
        self._report()
        self._sync_new_button()

    # ----------------------------------------------------------------- views

    def _on_view_toggled(self, button, name: str) -> None:
        if not button.get_active():
            return
        for other, widget in self._view_buttons.items():
            if other != name:
                widget.set_active(False)
        self._view = name
        self.stack.set_visible_child_name(name)
        self.search.set_visible(name == ALL_VIEW)
        self._active_list().unselect_all()
        self.resume_button.set_sensitive(False)
        self._sync_new_button()
        self._report()

    def _active_list(self) -> Gtk.ListBox:
        return self.all_list if self._view == ALL_VIEW else self.folder_list

    def _sync_new_button(self) -> None:
        if self._view == FOLDER_VIEW and self._chosen_folder():
            self.new_button.set_label("New session here")
        else:
            self.new_button.set_label("New session...")

    def _chosen_folder(self) -> str | None:
        if self._view != FOLDER_VIEW:
            return None
        chosen = self.chooser.get_filename()
        if chosen and os.path.isdir(chosen):
            return chosen
        return self.chooser.get_current_folder()

    # ------------------------------------------------------------- choosing

    def _on_row_selected(self, listbox, row) -> None:
        if row is not None and listbox is not self._active_list():
            return
        conversation = getattr(row, "conversation", None) if row else None
        self.resume_button.set_sensitive(conversation is not None)
        # Say what a click just did. A single click only selects, and without
        # this the dialog looks like it ignored the click entirely.
        if conversation is None:
            self._report()
        else:
            self.status.set_text(
                f"{conversation.title} — press Resume, or double-click")

    def _on_click(self, listbox, event) -> bool:
        """Open on a double click. A single click only selects.

        ListBox rows activate on a *single* click in GTK, so touching a row
        closed the dialog immediately — before the "Open in" choice could be
        changed, and while nothing was selected yet, so the response found no
        conversation and nothing opened at all.
        """
        if event.type != Gdk.EventType._2BUTTON_PRESS:
            return False
        row = listbox.get_row_at_y(int(event.y))
        if row is not None and getattr(row, "conversation", None) is not None:
            listbox.select_row(row)
            self.response(Gtk.ResponseType.OK)
        return False

    def _on_response(self, _dialog, response: int) -> None:
        if response == Gtk.ResponseType.ACCEPT:
            self.result = (NEW, self._chosen_folder(), self._target())
            return
        if response != Gtk.ResponseType.OK:
            return
        row = self._active_list().get_selected_row()
        conversation = getattr(row, "conversation", None) if row else None
        if conversation is not None:
            self.result = (RESUME, conversation.cwd, conversation.session_id,
                           self._target())
