"""Behaviour of the conversation dialog that only a real GTK widget can show.

Skipped without a display. The bug these cover was invisible to logic tests:
GTK activates a ListBox row on a *single* click, so touching a row closed the
dialog before anything was selected, and the response found no conversation
and opened nothing.
"""

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

if not os.environ.get("DISPLAY"):
    pytest.skip("needs an X display", allow_module_level=True)

gi = pytest.importorskip("gi")
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gtk  # noqa: E402

import history  # noqa: E402
import picker  # noqa: E402


def conversation(session_id="abc", title="Old work", cwd="/Users/lrn"):
    return history.Conversation(session_id=session_id, cwd=cwd, title=title,
                                modified=0.0)


def rows_of(listbox):
    return [r for r in listbox.get_children()
            if getattr(r, "conversation", None) is not None]


def settle(until=None, timeout_s=5.0):
    """Let GTK lay the widgets out, optionally waiting for a real allocation.

    get_row_at_y maps a click to a row through widget allocations, and those
    stay zero until the window has been mapped and laid out. Draining the
    event queue is not enough on its own: with nothing pending the drain
    returns at once, so a loop that only drains spins through its rounds in
    microseconds without giving GTK any time at all. That passed alone and
    failed inside the full suite, where mapping takes longer.
    """
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        while Gtk.events_pending():
            Gtk.main_iteration()
        if until is None or until.get_allocation().height > 1:
            return
        time.sleep(0.01)
    raise AssertionError("GTK never laid the widget out")


@pytest.fixture
def dialog():
    made = picker.ConversationPicker(
        None, set(), {}, windows=[("0x1", "Terminal 1")], current_wid="0x1")
    # Off the screen: these tests run against a real display, and a modal
    # dialog flashing over the user's work on every run is its own bug.
    made.move(-4000, -4000)
    made._loaded([conversation()])
    settle(until=rows_of(made.all_list)[0])
    yield made
    made.destroy()
    settle()


class FakeClick:
    def __init__(self, kind, y=1):
        self.type, self.y = kind, y


class TestSingleClick:
    def test_a_row_does_not_activate_on_a_single_click(self, dialog):
        assert rows_of(dialog.all_list)[0].get_activatable() is False

    def test_a_row_can_still_be_selected(self, dialog):
        assert rows_of(dialog.all_list)[0].get_selectable() is True

    def test_a_single_click_does_not_answer_the_dialog(self, dialog):
        dialog._on_click(dialog.all_list, FakeClick(Gdk.EventType.BUTTON_PRESS))
        assert dialog.result is None


class TestDoubleClick:
    def test_a_double_click_resumes_the_row_under_it(self, dialog):
        listbox = dialog.all_list
        row = rows_of(listbox)[0]
        listbox.unselect_all()
        dialog._on_click(listbox, FakeClick(Gdk.EventType._2BUTTON_PRESS,
                                            y=row.get_allocation().y + 1))
        assert dialog.result is not None
        assert dialog.result[0] == picker.RESUME
        assert dialog.result[2] == "abc"

    def test_it_selects_first_so_the_response_can_find_it(self, dialog):
        """The response reads the selection; activating without one opened
        nothing at all."""
        listbox = dialog.all_list
        row = rows_of(listbox)[0]
        listbox.unselect_all()
        dialog._on_click(listbox, FakeClick(Gdk.EventType._2BUTTON_PRESS,
                                            y=row.get_allocation().y + 1))
        assert listbox.get_selected_row() is row


class TestSelectionThenResume:
    def test_selecting_and_pressing_resume_opens_the_conversation(self, dialog):
        listbox = dialog.all_list
        listbox.select_row(rows_of(listbox)[0])
        dialog._on_response(dialog, Gtk.ResponseType.OK)
        assert dialog.result == (picker.RESUME, "/Users/lrn", "abc", "0x1")

    def test_the_chosen_window_travels_with_the_answer(self, dialog):
        dialog.targets.set_active_id(picker.NEW_WINDOW)
        listbox = dialog.all_list
        listbox.select_row(rows_of(listbox)[0])
        dialog._on_response(dialog, Gtk.ResponseType.OK)
        assert dialog.result[3] is None  # None means a window of its own

    def test_resume_with_nothing_selected_answers_nothing(self, dialog):
        dialog.all_list.unselect_all()
        dialog._on_response(dialog, Gtk.ResponseType.OK)
        assert dialog.result is None


class TestSelectionIsVisible:
    """A single click must not look like the dialog ignored it."""

    def test_selecting_says_what_to_do_next(self, dialog):
        dialog.all_list.select_row(rows_of(dialog.all_list)[0])
        settle()
        assert "Resume" in dialog.status.get_text()

    def test_the_conversation_is_named(self, dialog):
        dialog.all_list.select_row(rows_of(dialog.all_list)[0])
        settle()
        assert "Old work" in dialog.status.get_text()

    def test_clearing_the_selection_restores_the_count(self, dialog):
        listbox = dialog.all_list
        listbox.select_row(rows_of(listbox)[0])
        settle()
        listbox.unselect_all()
        settle()
        assert "conversation" in dialog.status.get_text()
