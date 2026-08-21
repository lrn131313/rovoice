"""rovoice — hold Space, speak Romanian, get English in a Claude Code prompt.

The window owns nothing but the interface. Recording, transcription, the
translation call and injection all run on a worker thread and report back via
GLib.idle_add, because the pipeline takes roughly 1.5s and blocking the GTK
main loop would freeze the level meter exactly when the user is watching it.

Space is handled as an ordinary key event on a focused window rather than a
global grab. Grabbing Space system-wide would make it impossible to type a
space in any other application.

Nothing here ever presses Enter.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib, Gtk, Pango  # noqa: E402

import inject  # noqa: E402
import sessions  # noqa: E402
import stt  # noqa: E402
import translate  # noqa: E402
from recorder import Recorder  # noqa: E402

HISTORY = os.path.expanduser("~/.local/share/rovoice/history.jsonl")
STATE = os.path.expanduser("~/.local/state/rovoice/target.json")
REFRESH_MS = 2000
METER_MS = 60


def _log(romanian: str, english: str | None, session: str, error: str | None) -> None:
    """Keep both languages. The prompt gets clean English; this keeps the
    original recoverable when a translation looks wrong."""
    os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
    record = {
        "at": datetime.now(timezone.utc).isoformat(),
        "session": session,
        "ro": romanian,
        "en": english,
        "error": error,
    }
    try:
        with open(HISTORY, "a") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _save_target(session) -> None:
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    try:
        with open(STATE, "w") as fh:
            json.dump({"pid": session.pid, "session_id": session.session_id}, fh)
    except OSError:
        pass


def _load_target() -> dict:
    try:
        with open(STATE) as fh:
            return json.load(fh)
    except (OSError, json.JSONDecodeError):
        return {}


class RoVoice(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(title="rovoice")
        self.set_default_size(460, 400)
        self.set_border_width(12)
        self.connect("destroy", Gtk.main_quit)

        self.recorder = Recorder()
        self.transcriber = stt.Transcriber()
        self.model_ready = False
        self.busy = False
        self.scanning = False
        self.sessions: list = []
        self.selected = None
        self.own_pid = os.getppid()
        self.wmap = sessions.WindowMap()

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.add(box)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header = Gtk.Label(xalign=0)
        header.set_markup("<b>Claude Code sessions</b>")
        top.pack_start(header, True, True, 0)
        self.scan_button = Gtk.Button(label="Find tabs")
        self.scan_button.set_tooltip_text(
            "Cycle through each terminal's tabs to discover which sessions "
            "they hold. Visible while it runs."
        )
        self.scan_button.connect("clicked", self.on_scan)
        top.pack_start(self.scan_button, False, False, 0)
        box.pack_start(top, False, False, 0)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_min_content_height(200)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.set_header_func(self._noop_header)
        self.listbox.connect("row-selected", self.on_row_selected)
        scroller.add(self.listbox)
        box.pack_start(scroller, True, True, 0)

        self.meter = Gtk.LevelBar()
        self.meter.set_min_value(0.0)
        self.meter.set_max_value(1.0)
        self.meter.set_sensitive(False)
        box.pack_start(self.meter, False, False, 0)

        self.status = Gtk.Label(xalign=0)
        self.status.set_line_wrap(True)
        box.pack_start(self.status, False, False, 0)

        self.result = Gtk.Label(xalign=0)
        self.result.set_line_wrap(True)
        self.result.set_lines(3)
        self.result.set_ellipsize(Pango.EllipsizeMode.END)
        self.result.set_selectable(True)
        box.pack_start(self.result, False, False, 0)

        self.connect("key-press-event", self.on_key_press)
        self.connect("key-release-event", self.on_key_release)

        self.set_status("Loading speech model…")
        threading.Thread(target=self._load_model, daemon=True).start()
        self.refresh_sessions()
        GLib.timeout_add(REFRESH_MS, self.refresh_sessions)
        GLib.timeout_add(METER_MS, self._tick_meter)

    # ---------------------------------------------------------------- model

    def _load_model(self) -> None:
        try:
            self.transcriber.load()
            GLib.idle_add(self._model_loaded, None)
        except Exception as exc:  # noqa: BLE001 - surfaced to the user verbatim
            GLib.idle_add(self._model_loaded, exc)

    def _model_loaded(self, error) -> bool:
        if error is None:
            self.model_ready = True
            self.set_status("Ready. Hold Space to talk.")
        else:
            self.set_status(f"Speech model failed to load: {error}")
        return False

    # ------------------------------------------------------------- sessions

    @staticmethod
    def _noop_header(row, before) -> None:
        """Group headings are rows of their own, so no separator func needed."""
        return None

    def refresh_sessions(self, force: bool = False) -> bool:
        if self.busy or self.recorder.recording or self.scanning:
            return True  # never reshuffle the list mid-utterance

        found = sessions.live_sessions(exclude_pid=self.own_pid)
        wins = sessions.windows()
        self.wmap.forget_missing(wins)
        learned = self.wmap.observe(found, wins)

        groups = sessions.group_by_window(found, wins, self.wmap)
        signature = [
            (title, [(s.pid, s.display_title, s.status) for s in members])
            for title, _, members in groups
        ]
        if not force and not learned and signature == getattr(self, "_signature", None):
            return True
        self._signature = signature
        self.sessions = found

        keep = self.selected.pid if self.selected else _load_target().get("pid")
        for child in self.listbox.get_children():
            self.listbox.remove(child)

        target_row = None
        for window_title, _wid, members in groups:
            heading = Gtk.ListBoxRow()
            heading.session = None
            heading.set_selectable(False)
            heading.set_activatable(False)
            label = Gtk.Label(xalign=0)
            # A terminal window is titled after whichever tab is in front, so
            # the heading is prefixed to distinguish "the window currently
            # showing X" from the session X itself.
            prefix = "Terminal" if _wid else "Not located yet"
            shown = f"{prefix}  ·  {window_title}" if _wid else prefix
            label.set_markup(
                f"<small><b>{GLib.markup_escape_text(shown)}</b>"
                f"  ·  {len(members)} tab{'s' if len(members) != 1 else ''}</small>"
            )
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_margin_top(8)
            label.set_margin_bottom(2)
            label.set_margin_start(4)
            heading.add(label)
            self.listbox.add(heading)

            for session in members:
                row = Gtk.ListBoxRow()
                row.session = session
                line = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
                line.set_border_width(6)
                line.set_margin_start(12)

                # Exactly what the terminal tab shows, so the two can be matched.
                name = Gtk.Label(xalign=0)
                name.set_markup(
                    f"<b>{GLib.markup_escape_text(session.display_title)}</b>"
                )
                name.set_ellipsize(Pango.EllipsizeMode.END)
                line.pack_start(name, False, False, 0)

                detail = Gtk.Label(xalign=0)
                detail.set_markup(
                    f"<small>{GLib.markup_escape_text(session.project)}"
                    f"  ·  {session.status}</small>"
                )
                detail.set_ellipsize(Pango.EllipsizeMode.END)
                line.pack_start(detail, False, False, 0)

                row.add(line)
                self.listbox.add(row)
                if session.pid == keep:
                    target_row = row

        self.listbox.show_all()
        if target_row is not None:
            self.listbox.select_row(target_row)
        elif not found:
            self.set_status("No Claude Code sessions running.")
        return True

    def on_scan(self, _button) -> None:
        """Walk each terminal's tabs so every session can be grouped."""
        if self.scanning or self.busy or self.recorder.recording:
            return
        self.scanning = True
        self.scan_button.set_sensitive(False)
        self.set_status("Looking through terminal tabs…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self) -> None:
        found = 0
        try:
            live = sessions.live_sessions(exclude_pid=self.own_pid)
            wins = sessions.windows()
            terminals = {w.wid for s in live for w in sessions.candidate_windows(s, wins)}
            by_title = {}
            for session in live:
                for title in session.titles:
                    by_title.setdefault(title, session)

            for wid in sorted(terminals):
                try:
                    for title in inject.scan_tabs(wid):
                        session = by_title.get(title)
                        if session is not None and self.wmap.remember(session, wid):
                            found += 1
                except inject.InjectError:
                    continue
        finally:
            GLib.idle_add(self._scan_done, found)

    def _scan_done(self, found: int) -> bool:
        self.scanning = False
        self.scan_button.set_sensitive(True)
        self.set_status(
            f"Located {found} session{'s' if found != 1 else ''}."
            if found else "No new sessions located."
        )
        self.refresh_sessions(force=True)
        return False

    def on_row_selected(self, _listbox, row) -> None:
        if row is None or getattr(row, "session", None) is None:
            return  # group heading, not a session
        self.selected = row.session
        _save_target(self.selected)
        if self.model_ready:
            self.set_status(f"Target: {self.selected.project}. Hold Space to talk.")

    # ------------------------------------------------------------ recording

    def on_key_press(self, _widget, event) -> bool:
        if Gtk.accelerator_name(event.keyval, 0) != "space":
            return False
        if self.recorder.recording or self.busy:
            return True  # key repeat while held, or a pipeline still running
        if not self.model_ready:
            self.set_status("Still loading the speech model…")
            return True
        if self.selected is None:
            self.set_status("Select a session first.")
            return True
        try:
            self.recorder.start()
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"Microphone error: {exc}")
            return True
        self.meter.set_sensitive(True)
        self.set_status(f"Listening… speak Romanian  →  {self.selected.project}")
        return True

    def on_key_release(self, _widget, event) -> bool:
        if Gtk.accelerator_name(event.keyval, 0) != "space":
            return False
        if not self.recorder.recording:
            return True
        peak = self.recorder.peak
        wav = self.recorder.stop()
        self.meter.set_value(0.0)
        self.meter.set_sensitive(False)

        if wav is None:
            self.set_status("Too short — hold Space while you speak.")
            return True
        if peak < 0.02:
            self.set_status("Almost no sound was recorded. Check the microphone.")
            os.remove(wav)
            return True

        self.busy = True
        self.set_status("Transcribing…")
        threading.Thread(target=self._pipeline, args=(wav, self.selected),
                         daemon=True).start()
        return True

    def _tick_meter(self) -> bool:
        if self.recorder.recording:
            self.meter.set_value(self.recorder.level)
        return True

    # ------------------------------------------------------------- pipeline

    def _pipeline(self, wav: str, session) -> None:
        romanian = english = None
        try:
            romanian = self.transcriber.transcribe(wav)
            if not romanian.strip():
                GLib.idle_add(self._done, session, None, None, "Nothing was said.")
                return
            GLib.idle_add(self.set_status, "Translating…")

            try:
                english = translate.translate(romanian)
                text = english
            except translate.TranslateError as exc:
                # Claude reads Romanian. Delivering the original beats losing
                # the utterance because the network blipped.
                text = f"[RO] {romanian}"
                GLib.idle_add(
                    self.set_status, f"Translation failed ({exc}); pasting Romanian."
                )

            window = sessions.find_window(session)
            if window is not None:
                candidates = [window.wid]
            else:
                # Session is in a background tab. Only search the terminal that
                # actually hosts it — never other applications.
                candidates = [w.wid for w in sessions.candidate_windows(session)]
            error = self._deliver(text, session, candidates)
            GLib.idle_add(self._done, session, romanian, english, error)
        except Exception as exc:  # noqa: BLE001 - reported, never swallowed
            GLib.idle_add(self._done, session, romanian, english, str(exc))
        finally:
            if os.path.exists(wav):
                os.remove(wav)

    def _deliver(self, text: str, session, candidates: list[str]) -> str | None:
        last = None
        for wid in candidates:
            try:
                inject.paste(text, wid, expect_titles=session.titles)
                return None
            except inject.InjectError as exc:
                last = str(exc)
        return last or "could not find that session in any window"

    def _done(self, session, romanian, english, error) -> bool:
        self.busy = False
        _log(romanian or "", english, session.label() if session else "?", error)
        if error:
            self.set_status(f"Not delivered: {error}")
        else:
            self.set_status(f"Pasted into {session.project}. Press Enter there to send.")
        if english or romanian:
            shown = english or romanian
            self.result.set_markup(
                f"<small>{GLib.markup_escape_text(shown)}</small>"
            )
        return False

    def set_status(self, text: str) -> bool:
        self.status.set_markup(f"<small>{GLib.markup_escape_text(text)}</small>")
        return False


def main() -> None:
    win = RoVoice()
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
