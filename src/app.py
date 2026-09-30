"""rovoice — hold Space, speak Romanian, get English in a Claude Code prompt.

The window owns the interface only. Recording, transcription, the translation
call and injection run on a worker thread and report back through
GLib.idle_add, because the pipeline takes roughly 1.5s and blocking the GTK
main loop would freeze the level meter exactly while the user is watching it.

Space is an ordinary key event on a focused window, not a global grab.
Grabbing Space system-wide would make it impossible to type a space anywhere
else.

Nothing here ever presses Enter.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

import audio  # noqa: E402
import inject  # noqa: E402
from logs import log, setup as setup_logs  # noqa: E402
import picker  # noqa: E402
import sessions  # noqa: E402
import stt  # noqa: E402
import terminals  # noqa: E402
import translate  # noqa: E402
from recorder import Recorder  # noqa: E402
from style import CSS  # noqa: E402

HISTORY = os.path.expanduser("~/.local/share/rovoice/history.jsonl")
STATE = os.path.expanduser("~/.local/state/rovoice/target.json")
RECENTS = os.path.expanduser("~/.local/state/rovoice/recent-folders.json")
CONFIG = os.path.expanduser("~/.config/rovoice/config.json")
ICON_NAME = "rovoice"
ICON_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "..", "share", "rovoice.svg")
REFRESH_MS = 2000
# The accessibility read has no timeout of its own and gnome-terminal can sit
# on it. After this long the scan is abandoned rather than allowed to wedge
# the list for the rest of the session.
SCAN_STUCK_S = 8.0
METER_MS = 60
DEFAULT_HISTORY_DAYS = 7

BADGE = {"busy": "badge-busy", "idle": "badge-idle",
         "shell": "badge-shell", "waiting": "badge-wait"}


# ----------------------------------------------------------------- storage

def _config() -> dict:
    try:
        with open(CONFIG) as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def history_days() -> int:
    """How long to keep transcripts. 0 disables the log entirely."""
    value = _config().get("history_days", DEFAULT_HISTORY_DAYS)
    return value if isinstance(value, int) and value >= 0 else DEFAULT_HISTORY_DAYS


def _prune(days: int) -> None:
    if not os.path.exists(HISTORY):
        return
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    kept = []
    try:
        with open(HISTORY) as fh:
            for line in fh:
                try:
                    stamp = datetime.fromisoformat(json.loads(line)["at"]).timestamp()
                except (json.JSONDecodeError, KeyError, ValueError):
                    continue
                if stamp >= cutoff:
                    kept.append(line)
        tmp = HISTORY + ".tmp"
        with open(tmp, "w") as fh:
            fh.writelines(kept)
        os.replace(tmp, HISTORY)
    except OSError:
        pass


def _log(romanian: str, english: str | None, session: str, error: str | None) -> None:
    """Keep both languages so a bad translation can be traced to what was said.

    This log turned a silent paste failure into an immediate answer once
    already. Set history_days to 0 in ~/.config/rovoice/config.json to disable.
    """
    days = history_days()
    if days == 0:
        return
    os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
    try:
        with open(HISTORY, "a") as fh:
            fh.write(json.dumps({
                "at": datetime.now(timezone.utc).isoformat(),
                "session": session, "ro": romanian, "en": english, "error": error,
            }, ensure_ascii=False) + "\n")
    except OSError:
        pass
    _prune(days)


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


def load_language() -> str:
    value = _config().get("language", translate.DEFAULT_LANGUAGE)
    return value if value in translate.LANGUAGES else translate.DEFAULT_LANGUAGE


def save_language(code: str) -> None:
    config = _config()
    config["language"] = code
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    try:
        with open(CONFIG, "w") as fh:
            json.dump(config, fh, indent=2)
    except OSError:
        pass


def load_input_device() -> str | None:
    value = _config().get("input_device")
    return value if isinstance(value, str) and value else None


def save_input_device(device_id: str | None) -> None:
    config = _config()
    if device_id and device_id != audio.DEFAULT_ID:
        config["input_device"] = device_id
    else:
        config.pop("input_device", None)
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    try:
        with open(CONFIG, "w") as fh:
            json.dump(config, fh, indent=2)
    except OSError:
        pass


def clean_environment(env: dict | None = None) -> dict:
    """Environment for a new terminal, with Claude Code's markers removed.

    If this app was itself started from inside a Claude Code session it
    inherits that session's variables, and passes them to any terminal it
    spawns. Claude Code then sees CLAUDE_CODE_CHILD_SESSION and starts in
    child-session mode: transcript saving off, and no entry in
    ~/.claude/sessions, so the new session never appears in this list and
    cannot be dictated into.

    Stripping the whole CLAUDE* family is deliberate — CLAUDECODE,
    CLAUDE_CODE_SESSION_ID, CLAUDE_CODE_MESSAGING_SOCKET and the rest all
    describe the parent session, and none of them should survive into an
    unrelated one.
    """
    source = os.environ if env is None else env
    return {k: v for k, v in source.items() if not k.upper().startswith("CLAUDE")}


def terminal_command(folder: str, resume_id: str | None = None,
                     new_window: bool = False) -> list[str]:
    """How to launch a Claude Code terminal.

    The gnome-terminal command line, never its D-Bus interface: driving that
    (Factory0/Exec/new-terminal) crashed gnome-terminal-server during
    development, and one process owns every window, so every session died with
    it.

    --tab attaches to whichever window is in front, so it is left off when a
    window of its own is wanted.
    """
    claude = ["claude", "--dangerously-skip-permissions"]
    if resume_id:
        # -r takes the session id directly, so the tab arrives on the old
        # conversation instead of Claude Code's own picker.
        claude += ["-r", resume_id]
    launch = ["gnome-terminal"]
    if not new_window:
        launch.append("--tab")
    launch.append(f"--working-directory={folder}")
    return launch + ["--"] + claude


def shell_command(folder: str, resume_id: str | None = None) -> str:
    """What to type into a freshly opened tab.

    A new tab starts in the home directory rather than inheriting anything, so
    the cd is not optional. Quoted, because real project folders here contain
    spaces — "BASE o1 sniper" among them.
    """
    parts = ["cd", shlex.quote(folder), "&&",
             "claude", "--dangerously-skip-permissions"]
    if resume_id:
        parts += ["-r", shlex.quote(resume_id)]
    return " ".join(parts)


def newly_arrived(live: list, folder: str, known_pids: set,
                  session_id: str | None = None) -> object | None:
    """The session that has appeared since the snapshot, if any.

    A resumed conversation keeps its session id — verified against a real
    resume — so that identifies it exactly. A new one has no id to expect and
    is matched on its working directory instead, which is why the pid snapshot
    is needed: it tells a new session apart from those already in that folder.
    """
    target = os.path.realpath(folder)
    for session in live:
        if session.pid in known_pids:
            continue
        if session_id is not None:
            if session.session_id == session_id:
                return session
            continue
        try:
            if os.path.realpath(session.cwd) == target:
                return session
        except OSError:
            continue
    return None


def close_session(pid: int) -> bool:
    """Ask a Claude Code session to exit.

    SIGTERM rather than SIGKILL: Claude Code writes its transcript as it goes
    and shuts down cleanly, so the conversation stays resumable with
    `claude --resume` in the same folder.
    """
    try:
        os.kill(pid, signal.SIGTERM)
        return True
    except (ProcessLookupError, PermissionError, OSError):
        return False


def load_recents() -> list[str]:
    """Folders recently used to start a session, newest first."""
    try:
        with open(RECENTS) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(data, list):
        return []
    return [p for p in data if isinstance(p, str) and os.path.isdir(p)]


def remember_folder(path: str, keep: int = 8) -> None:
    ordered = [path] + [p for p in load_recents() if p != path]
    os.makedirs(os.path.dirname(RECENTS), exist_ok=True)
    try:
        with open(RECENTS, "w") as fh:
            json.dump(ordered[:keep], fh, indent=2)
    except OSError:
        pass


CLAUDE_CONFIG = os.path.expanduser("~/.claude.json")


def trust_folder(path: str) -> bool:
    """Pre-accept Claude Code's trust prompt for one folder.

    Claude Code asks "is this a project you trust?" the first time it opens a
    directory, and will not register the session until answered — which leaves
    a tab sitting at a prompt instead of ready to dictate into.

    Only ever called for a folder the user picked in the file chooser, which
    is the same deliberate act the prompt is asking them to confirm. It is not
    applied to anything else.

    The config file is also written by running Claude Code sessions, so the
    read-modify-write window is kept short and the replacement is atomic.
    """
    path = os.path.realpath(path)
    try:
        with open(CLAUDE_CONFIG) as fh:
            config = json.load(fh)
    except (OSError, json.JSONDecodeError):
        return False

    projects = config.setdefault("projects", {})
    if not isinstance(projects, dict):
        return False
    entry = projects.get(path)
    if not isinstance(entry, dict):
        entry = {}
        projects[path] = entry
    if entry.get("hasTrustDialogAccepted") is True:
        return True
    entry["hasTrustDialogAccepted"] = True

    tmp = CLAUDE_CONFIG + ".rovoice.tmp"
    try:
        with open(tmp, "w") as fh:
            json.dump(config, fh, indent=2)
        with open(tmp) as fh:  # never replace the real file with junk
            json.load(fh)
        os.replace(tmp, CLAUDE_CONFIG)
        return True
    except (OSError, json.JSONDecodeError):
        if os.path.exists(tmp):
            os.remove(tmp)
        return False


def folder_suggestions(_unused=None) -> list[str]:
    """Shortcut folders for the picker: recent choices, then live projects.

    Deduplicated and ordered so the most likely choice is nearest the top.
    """
    out: list[str] = []
    for path in load_recents():
        if path not in out:
            out.append(path)
    for session in sessions.live_sessions():
        if os.path.isdir(session.cwd) and session.cwd not in out:
            out.append(session.cwd)
    for path in (os.path.expanduser("~/Projects"), os.path.expanduser("~")):
        if os.path.isdir(path) and path not in out:
            out.append(path)
    return out


# --------------------------------------------------------------- grouping

def _title_pool(live: list) -> dict[str, list]:
    """Title to every session that could be displaying it, in order.

    Two sessions genuinely can share a title — the same conversation topic
    opened twice produces the same aiTitle. Mapping a title to a single
    session dropped the second one out of its terminal group entirely.
    """
    pool: dict[str, list] = {}
    for session in live:
        for title in session.titles:
            pool.setdefault(title, []).append(session)
    # Sessions arrive newest first, but tabs are appended left to right, so the
    # oldest untitled session sits in the leftmost placeholder tab.
    if sessions.PLACEHOLDER_TITLE in pool:
        pool[sessions.PLACEHOLDER_TITLE].reverse()
    return pool


def resolve_tabs(live: list, layout: list) -> dict[int, tuple[str, int]]:
    """Where each session sits: pid -> (window id, tab index).

    Tabs are walked left to right and each claims the next unclaimed session
    carrying that title, so duplicates are separated by position — the one
    piece of information that is never ambiguous.
    """
    pool = _title_pool(live)
    taken: set[int] = set()
    placed: dict[int, tuple[str, int]] = {}

    for terminal in layout:
        if not terminal.wid:
            continue
        for index, tab in enumerate(terminal.tabs):
            for session in pool.get(tab, []):
                if session.pid not in taken:
                    placed[session.pid] = (terminal.wid, index)
                    taken.add(session.pid)
                    break
    return placed


def build_groups(live: list, layout: list) -> list[tuple[str, str | None, list]]:
    """Sessions arranged under the terminal window holding them.

    Tab order comes from the accessibility tree, so the list matches the tab
    bar left to right. Sessions in no known window still appear, so they stay
    reachable.
    """
    placed = resolve_tabs(live, layout)
    by_pid = {s.pid: s for s in live}

    groups: list[tuple[str, str | None, list]] = []
    for terminal in layout:
        if not terminal.wid:
            continue
        members = [by_pid[pid] for pid, (wid, _i) in
                   sorted(placed.items(), key=lambda kv: kv[1][1])
                   if wid == terminal.wid and pid in by_pid]
        if members:
            groups.append((terminal.title, terminal.wid, members))

    leftover = [s for s in live if s.pid not in placed]
    if leftover:
        groups.append(("Not located", None, leftover))
    return groups


# -------------------------------------------------------------------- app

class RoVoice(Gtk.Window):
    def __init__(self) -> None:
        super().__init__(title="RoVoice")
        self.get_style_context().add_class("rovoice")
        self.set_icon_name(ICON_NAME)
        if not Gtk.IconTheme.get_default().has_icon(ICON_NAME):
            try:
                self.set_icon_from_file(os.path.normpath(ICON_FILE))
            except GLib.Error:
                pass
        self.set_default_size(430, 500)
        self.connect("destroy", Gtk.main_quit)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        self.recorder = Recorder(device=load_input_device())
        self.transcriber = stt.Transcriber()
        self.model_ready = False
        self.busy = False
        self.selected = None
        self.own_pid = os.getppid()
        self._signature = None
        self._seconds = 0
        self.language = load_language()
        self._lang_updating = False
        self._tab_pos: dict[int, tuple[str, int]] = {}

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(root)
        root.pack_start(self._build_header(), False, False, 0)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_border_width(10)
        # Overlay scrolling floats the bar on top of the content, where it
        # covers the + button and the right edge of every row, and swallows
        # clicks meant for them. Reserving its own column costs a few pixels
        # and keeps everything clickable.
        scroller.set_overlay_scrolling(False)
        self.listbox = Gtk.ListBox()
        self.listbox.get_style_context().add_class("sessions")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-selected", self.on_row_selected)
        scroller.add(self.listbox)
        root.pack_start(scroller, True, True, 0)

        root.pack_start(self._build_footer(), False, False, 0)

        self.connect("key-press-event", self.on_key_press)
        self.connect("key-release-event", self.on_key_release)

        self.set_status("Loading speech model")
        threading.Thread(target=self._load_model, daemon=True).start()
        log.info("window built, own_pid=%s (sessions from this pid are hidden)",
                 self.own_pid)
        self._scanning = False
        self._scan_started = 0.0
        self._scan_generation = 0
        self._layout: list = []
        self.sessions = []
        self._await_session = None
        self._history_cache: dict = {}
        self._window_labels: dict[str, str] = {}
        self.refresh(force=True)
        GLib.timeout_add(REFRESH_MS, self.refresh)
        GLib.timeout_add(METER_MS, self._tick_meter)

    def _build_header(self) -> Gtk.Widget:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        bar.set_border_width(12)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        title = Gtk.Label(xalign=0, label="RoVoice")
        title.get_style_context().add_class("brand")
        text.pack_start(title, False, False, 0)
        sub = Gtk.Label(xalign=0, label="Romanian dictation for Claude Code")
        sub.get_style_context().add_class("brand-sub")
        text.pack_start(sub, False, False, 0)
        bar.pack_start(text, True, True, 0)

        # Output language. Replaces the Romanian flag, which only ever
        # restated the input language and told the user nothing they could act
        # on. Prompting Claude in Chinese pulls its answers and searches toward
        # Chinese sources, which for trading and crypto are far deeper.
        toggle = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        toggle.get_style_context().add_class("langtoggle")
        toggle.set_valign(Gtk.Align.CENTER)
        self.lang_buttons = {}
        for code, meta in translate.LANGUAGES.items():
            button = Gtk.ToggleButton(label=meta["label"])
            button.get_style_context().add_class("langbtn")
            # Native-script labels (中文 / 日本語) were not recognisable at a
            # glance; two-letter codes plus a tooltip are.
            button.set_tooltip_text(
                f"Write the prompt in {meta['name']} "
                f"— you still speak Romanian")
            button.set_active(code == self.language)
            button.connect("toggled", self.on_language_toggled, code)
            self.lang_buttons[code] = button
            toggle.pack_start(button, False, False, 0)
        bar.pack_start(toggle, False, False, 0)

        # Always present. The per-terminal "+" needs the terminal's tab list
        # from the accessibility bus, and gnome-terminal is kept off that bus
        # (the no-a11y-keysnooper drop-in stops a key-snooper crash), so those
        # headings never appear. This one opens a new window instead.
        new_chat = Gtk.Button()
        new_chat.set_image(Gtk.Image.new_from_icon_name(
            "list-add-symbolic", Gtk.IconSize.SMALL_TOOLBAR))
        new_chat.get_style_context().add_class("syncbtn")
        new_chat.set_valign(Gtk.Align.CENTER)
        new_chat.set_relief(Gtk.ReliefStyle.NONE)
        new_chat.set_tooltip_text("Start or resume a Claude Code conversation")
        new_chat.connect("clicked", self.on_add_tab, None)
        bar.pack_start(new_chat, False, False, 0)

        sync = Gtk.Button()
        sync.set_image(Gtk.Image.new_from_icon_name(
            "view-refresh-symbolic", Gtk.IconSize.SMALL_TOOLBAR))
        sync.get_style_context().add_class("syncbtn")
        sync.set_valign(Gtk.Align.CENTER)
        sync.set_relief(Gtk.ReliefStyle.NONE)
        sync.set_tooltip_text(
            "Re-read terminals and sessions now "
            "(the list also refreshes on its own every 2 seconds)")
        sync.connect("clicked", self.on_sync)
        bar.pack_start(sync, False, False, 0)

        mic = Gtk.MenuButton()
        mic.set_image(Gtk.Image.new_from_icon_name(
            "audio-input-microphone-symbolic", Gtk.IconSize.SMALL_TOOLBAR))
        mic.get_style_context().add_class("syncbtn")
        mic.set_valign(Gtk.Align.CENTER)
        mic.set_relief(Gtk.ReliefStyle.NONE)
        mic.set_tooltip_text("Choose which microphone to record from")
        self.mic_popover = Gtk.Popover()
        self.mic_popover.get_style_context().add_class("rovoice")
        mic.set_popover(self.mic_popover)
        mic.connect("toggled", self.on_mic_menu)
        bar.pack_start(mic, False, False, 0)
        return bar

    # ------------------------------------------------------------ microphone

    def on_mic_menu(self, button) -> None:
        if button.get_active():
            self._build_mic_menu()

    def _build_mic_menu(self) -> None:
        """List the inputs and start listening to each for signal.

        Probing takes about a second per device, so it runs on a worker thread
        and each row fills in as its answer arrives.
        """
        for child in self.mic_popover.get_children():
            self.mic_popover.remove(child)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_border_width(10)
        title = Gtk.Label(label="MICROPHONE", xalign=0)
        title.get_style_context().add_class("group-head")
        box.pack_start(title, False, False, 0)

        listbox = Gtk.ListBox()
        listbox.get_style_context().add_class("sessions")
        listbox.set_selection_mode(Gtk.SelectionMode.NONE)
        current = self.recorder.device or audio.DEFAULT_ID
        self._mic_status = {}
        found = audio.devices()
        for device in found:
            row = Gtk.ListBoxRow()
            row.device_id = device.id
            line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            name = Gtk.Label(label=device.label, xalign=0)
            name.get_style_context().add_class("session-name")
            if device.id == current:
                name.get_style_context().add_class("chosen")
            line.pack_start(name, True, True, 0)
            state = Gtk.Label(label="listening", xalign=1)
            state.get_style_context().add_class("session-meta")
            line.pack_end(state, False, False, 0)
            self._mic_status[device.id] = state
            row.add(line)
            listbox.add(row)
        listbox.connect("row-activated", self.on_mic_chosen)
        box.pack_start(listbox, False, False, 0)
        box.show_all()
        self.mic_popover.add(box)
        threading.Thread(target=self._probe_mics, args=(found,),
                         daemon=True).start()

    def _probe_mics(self, found: list) -> None:
        for device in found:
            GLib.idle_add(self._mic_probed, device.id, audio.probe(device.id))

    def _mic_probed(self, device_id: str, reading) -> bool:
        label = self._mic_status.get(device_id)
        if label is not None:
            label.set_text(reading.state)
            label.get_style_context().add_class(
                "badge-idle" if reading.usable else "problem")
        return False

    def on_mic_chosen(self, _listbox, row) -> None:
        device_id = getattr(row, "device_id", None)
        if device_id is None:
            return
        self.recorder.device = (None if device_id == audio.DEFAULT_ID
                                else device_id)
        save_input_device(device_id)
        self.mic_popover.popdown()
        self.set_status(f"Microphone: {audio.label_for(self.recorder.device)}")

    def on_sync(self, _button) -> None:
        before = len(self.sessions)
        self.refresh(force=True)
        now = len(self.sessions)
        if now > before:
            self.set_status(f"Found {now - before} new session"
                            f"{'s' if now - before != 1 else ''}")
        elif now < before:
            self.set_status("Session list updated")
        elif self.model_ready:
            self.set_ready()

    def on_language_toggled(self, button, code: str) -> None:
        if self._lang_updating:
            return
        if not button.get_active():
            button.set_active(True)  # a segmented control always has a choice
            return
        self._lang_updating = True
        for other, widget in self.lang_buttons.items():
            if other != code:
                widget.set_active(False)
        self._lang_updating = False

        self.language = code
        save_language(code)
        if self.model_ready:
            self.set_ready()

    def _build_footer(self) -> Gtk.Widget:
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        footer.get_style_context().add_class("footer")
        footer.set_border_width(12)

        self.meter = Gtk.LevelBar()
        self.meter.get_style_context().add_class("mic")
        self.meter.set_min_value(0.0)
        self.meter.set_max_value(1.0)
        footer.pack_start(self.meter, False, False, 0)

        self.status = Gtk.Label(xalign=0)
        self.status.set_line_wrap(True)
        footer.pack_start(self.status, False, False, 0)

        self.result = Gtk.Label(xalign=0)
        self.result.set_line_wrap(True)
        self.result.set_lines(2)
        self.result.set_ellipsize(Pango.EllipsizeMode.END)
        self.result.set_selectable(True)
        self.result.get_style_context().add_class("result")
        footer.pack_start(self.result, False, False, 0)
        return footer

    # ---------------------------------------------------------------- model

    def _load_model(self) -> None:
        started = time.monotonic()
        log.info("speech model: loading")
        try:
            self.transcriber.load()
            log.info("speech model: ready in %.1fs",
                     time.monotonic() - started)
            GLib.idle_add(self._model_loaded, None)
        except Exception as exc:  # noqa: BLE001 - shown to the user verbatim
            log.exception("speech model failed to load")
            GLib.idle_add(self._model_loaded, exc)

    def _model_loaded(self, error) -> bool:
        if error is None:
            self.model_ready = True
            self.set_ready()
        else:
            self.set_status(f"Speech model failed: {error}", problem=True)
        return False

    # ------------------------------------------------------------- sessions

    def _refresh_once(self) -> bool:
        """One-shot refresh. Returns False so the timer does not repeat.

        refresh() returns True to keep its own 2s timer alive, so scheduling it
        directly with timeout_add installed a second permanent timer every time
        a tab was added. Enough of those and the terminal is being interrogated
        several times a second, which is what made the window stop responding.
        """
        self.refresh(force=True)
        return False

    def refresh(self, force: bool = False) -> bool:
        """Ask for a scan. The scan itself runs on a worker thread.

        terminals.layout() is a synchronous accessibility call into
        gnome-terminal-server, and that server answers when it feels like it —
        measured between 7ms and 45ms idle, and far worse while a session is
        printing. On the GTK main loop that is a frozen window, reliably during
        exactly the moments a Claude Code session is busy working.
        """
        if self.busy or self.recorder.recording:
            return True  # never reshuffle mid-utterance
        if self._scanning:
            waited = time.monotonic() - self._scan_started
            if waited < SCAN_STUCK_S:
                return True  # a scan is already out; do not queue another
            # Stuck. Abandon it: its answer, if it ever comes, is ignored.
            log.warning("scan %d stuck for %.1fs, abandoning it",
                        self._scan_generation, waited)
            self._scan_generation += 1
        self._scanning = True
        self._scan_started = time.monotonic()
        threading.Thread(target=self._scan_worker,
                         args=(force, self._scan_generation),
                         daemon=True).start()
        return True

    def _scan_worker(self, force: bool, generation: int) -> None:
        """Read the sessions, show them, then read the terminals.

        Deliberately in that order and in two steps. Sessions come from files
        under ~/.claude and take about five milliseconds; reading the terminal
        tabs goes over the accessibility bus, which has no timeout and can sit
        there indefinitely if gnome-terminal is busy. Doing both before
        showing anything meant one slow read left the window empty with no
        way to tell whether there were simply no sessions.
        """
        started = time.monotonic()
        try:
            live = sessions.live_sessions(exclude_pid=self.own_pid)
        except Exception as exc:  # noqa: BLE001 - worker thread; report, keep polling
            log.exception("scan %d: reading sessions failed", generation)
            GLib.idle_add(self._scan_failed, str(exc), generation)
            return
        log.info("scan %d: %d sessions in %.0fms", generation, len(live),
                 (time.monotonic() - started) * 1000)
        # Grouped by whatever the terminals looked like last time, which is
        # right far more often than it is wrong, and corrected a moment later.
        GLib.idle_add(self._apply_scan, live, self._layout, force,
                      generation, False)
        started = time.monotonic()
        try:
            layout = terminals.layout()
        except Exception as exc:  # noqa: BLE001 - worker thread; report, keep polling
            log.exception("scan %d: reading terminals failed", generation)
            GLib.idle_add(self._scan_failed, str(exc), generation)
            return
        took = (time.monotonic() - started) * 1000
        if took > 1000:
            log.warning("scan %d: terminals took %.0fms", generation, took)
        else:
            log.info("scan %d: %d terminals in %.0fms", generation,
                     len(layout), took)
        self._layout = layout
        GLib.idle_add(self._apply_scan, live, layout, force, generation, True)

    def _scan_failed(self, message: str, generation: int) -> bool:
        if generation != self._scan_generation:
            log.info("ignoring failure from abandoned scan %d", generation)
            return False
        self._scanning = False
        self.set_status(f"Cannot read terminals: {message}", problem=True)
        return False

    def _apply_scan(self, live: list, layout: list, force: bool,
                    generation: int, final: bool) -> bool:
        """Put a scan's result on screen.

        Wrapped, because this runs as a GLib callback: an exception here is
        printed to a stderr nobody sees when the app is started from its
        desktop icon, the callback is dropped, and the window is left showing
        an empty list with no hint that anything went wrong.
        """
        try:
            return self._render(live, layout, force, generation, final)
        except Exception:  # noqa: BLE001 - logged and surfaced, never swallowed
            log.exception("rendering the session list failed")
            self._scanning = False
            self.set_status("Session list failed — see the log", problem=True)
            return False

    def _render(self, live: list, layout: list, force: bool,
                generation: int, final: bool) -> bool:
        if generation != self._scan_generation:
            log.info("ignoring result from abandoned scan %d (now on %d)",
                     generation, self._scan_generation)
            return False  # an abandoned scan answering long after the fact
        if final:
            self._scanning = False
        if self.busy or self.recorder.recording:
            return False
        groups = build_groups(live, layout)

        # Tab positions, so delivery can jump straight to the right tab.
        # Shares resolve_tabs with the grouping, so the list the user sees and
        # the tab text is sent to can never disagree.
        self._tab_pos = resolve_tabs(live, layout)

        signature = [(t, [(s.pid, s.display_title, s.status) for s in m])
                     for t, _w, m in groups]
        if not force and signature == self._signature:
            return False
        self._signature = signature
        self.sessions = live

        keep = self.selected.pid if self.selected else _load_target().get("pid")
        if self._await_session:
            folder, known, expect = self._await_session
            arrived = newly_arrived(live, folder, known, expect)
            if arrived is not None:
                keep = arrived.pid
                self._await_session = None
        for child in self.listbox.get_children():
            self.listbox.remove(child)

        target_row = None
        numbered = [g for g in groups if g[1]]
        self._window_labels = {}
        for title, wid, members in groups:
            # A window is titled after whichever tab is in front, so using it
            # as the group label repeats a row below and reads as if the
            # group belonged to that one session. Number the terminals
            # instead; the tabs inside identify which is which.
            if wid:
                index = numbered.index((title, wid, members)) + 1
                heading = f"Terminal {index}" if len(numbered) > 1 else "Terminal"
                self._window_labels[wid] = heading
            else:
                heading = title
            self.listbox.add(self._group_heading(heading, wid, len(members)))
            for session in members:
                row = self._session_row(session)
                self.listbox.add(row)
                if session.pid == keep:
                    target_row = row

        self.listbox.show_all()
        log.info("rendered %d session%s in %d group%s (final=%s)",
                 len(live), "" if len(live) == 1 else "s",
                 len(groups), "" if len(groups) == 1 else "s", final)
        if target_row is not None:
            self.listbox.select_row(target_row)
        elif not live:
            self.set_status("No Claude Code sessions running", problem=True)
        return False

    def _group_heading(self, title: str, wid: str | None, count: int) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.session = None
        row.get_style_context().add_class("heading")
        row.set_selectable(False)
        row.set_activatable(False)

        line = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        label = Gtk.Label(xalign=0, label=title.upper())
        label.get_style_context().add_class("group-head")
        # No ellipsis: these labels are short ("Terminal 2"), and GTK was
        # squeezing them to "TERMIN…" to give room to the widgets beside it.
        label.set_ellipsize(Pango.EllipsizeMode.NONE)
        line.pack_start(label, False, False, 0)

        count_label = Gtk.Label(
            xalign=0, label=f"{count} tab{'s' if count != 1 else ''}")
        count_label.get_style_context().add_class("group-count")
        line.pack_start(count_label, True, True, 0)

        if wid:
            add = Gtk.Button(label="+")
            add.get_style_context().add_class("addtab")
            add.set_tooltip_text("Open a new Claude Code tab in this terminal")
            add.connect("clicked", self.on_add_tab, wid)
            line.pack_start(add, False, False, 0)

        row.add(line)
        return row

    def _session_row(self, session) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.session = session

        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        line = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)

        name = Gtk.Label(xalign=0, label=session.display_title)
        name.get_style_context().add_class("session-name")
        name.set_ellipsize(Pango.EllipsizeMode.END)
        line.pack_start(name, False, False, 0)

        meta = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        project = Gtk.Label(xalign=0, label=session.project)
        project.get_style_context().add_class("session-meta")
        project.set_ellipsize(Pango.EllipsizeMode.END)
        meta.pack_start(project, False, False, 0)

        badge = Gtk.Label(xalign=0, label=session.status.upper())
        badge.get_style_context().add_class(
            BADGE.get(session.status, "badge-idle"))
        meta.pack_end(badge, False, False, 0)
        line.pack_start(meta, False, False, 0)

        outer.pack_start(line, True, True, 0)

        close = Gtk.Button(label="×")
        close.get_style_context().add_class("closebtn")
        close.set_valign(Gtk.Align.CENTER)
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_tooltip_text(f"Close {session.display_title}")
        close.connect("clicked", self.on_close_session, session)
        outer.pack_end(close, False, False, 0)

        row.add(outer)
        return row

    def on_close_session(self, _button, session) -> None:
        """Confirm, then end the session. It stays resumable afterwards."""
        dialog = Gtk.MessageDialog(
            transient_for=self, modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.NONE,
            text=f"Close “{session.display_title}”?",
        )
        dialog.format_secondary_text(
            f"The session in {session.project} will exit. Its conversation is "
            f"kept — resume it later with “claude --resume” in that folder."
        )
        dialog.add_buttons("Keep it", Gtk.ResponseType.CANCEL,
                           "Close session", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        response = dialog.run()
        dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return

        if close_session(session.pid):
            if self.selected is not None and self.selected.pid == session.pid:
                self.selected = None
            self.set_status(f"Closed {session.display_title}")
            GLib.timeout_add(700, self._refresh_once)
        else:
            self.set_status("Could not close that session", problem=True)

    def on_row_selected(self, _listbox, row) -> None:
        if row is None or getattr(row, "session", None) is None:
            return
        self.selected = row.session
        _save_target(self.selected)
        if self.model_ready:
            self.set_ready()

    # ------------------------------------------------------------ new tab

    def on_add_tab(self, _button, wid: str | None) -> None:
        """Resume an earlier conversation here, or start a new one."""
        dialog = picker.ConversationPicker(
            self, {s.session_id for s in self.sessions}, self._history_cache,
            shortcuts=folder_suggestions(),
            windows=list(self._window_labels.items()), current_wid=wid)
        dialog.run()
        choice = dialog.result
        dialog.destroy()
        if choice is None:
            return
        if choice[0] == picker.RESUME:
            _, folder, session_id, target = choice
            self._start(target, folder, resume_id=session_id)
            return

        # The Folders view already knows which folder is meant, so only the
        # All view still needs the separate chooser.
        _, folder, target = choice
        folder = folder or self._choose_folder()
        if folder is None:
            return
        self._start(target, folder)

    def _start(self, wid: str | None, folder: str,
               resume_id: str | None = None) -> None:
        remember_folder(folder)
        # Answer the trust prompt ahead of time, otherwise the new tab stops
        # at a question instead of arriving ready to dictate into.
        trust_folder(folder)
        self.set_status(
            f"{'Resuming' if resume_id else 'Starting'} Claude Code in "
            f"{os.path.basename(folder) or folder}")
        # A session started deliberately is the one the user means to talk to,
        # so hand it the selection as soon as it registers. Snapshot the pids
        # first: that is what tells the new session apart from the ones that
        # were already there.
        self._await_session = (folder, {s.pid for s in self.sessions}, resume_id)
        GLib.timeout_add(30000, self._give_up_waiting, folder)
        threading.Thread(target=self._add_tab_worker,
                         args=(wid, folder, resume_id), daemon=True).start()

    def _give_up_waiting(self, folder: str) -> bool:
        """Stop expecting a session that never registered.

        Without this a failed start would leave the app ready to hijack the
        selection much later, whenever something happened to appear in that
        folder.
        """
        if self._await_session and self._await_session[0] == folder:
            self._await_session = None
        return False

    def _choose_folder(self) -> str | None:
        dialog = Gtk.FileChooserDialog(
            title="Start Claude Code in…", parent=self,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_buttons("Cancel", Gtk.ResponseType.CANCEL,
                           "Start here", Gtk.ResponseType.OK)
        dialog.set_default_response(Gtk.ResponseType.OK)

        # Folders already in use are the ones most likely wanted again.
        for path in folder_suggestions():
            try:
                dialog.add_shortcut_folder(path)
            except GLib.Error:
                pass

        recents = load_recents()
        start = recents[0] if recents else os.path.expanduser("~/Projects")
        if os.path.isdir(start):
            dialog.set_current_folder(start)

        chosen = None
        if dialog.run() == Gtk.ResponseType.OK:
            chosen = dialog.get_filename()
        dialog.destroy()
        return chosen

    def _add_tab_worker(self, wid: str | None, folder: str,
                        resume_id: str | None = None) -> None:
        """Open a Claude Code tab in a terminal, then hand focus back.

        Uses the gnome-terminal command line, not its D-Bus interface. Driving
        that interface (Factory0/Exec/new-terminal) crashed
        gnome-terminal-server during development, and one process owns every
        window, so every session died with it.

        --working-directory is what makes the session indistinguishable from
        one started by hand: Claude Code records that cwd, so `claude
        --resume` run in the same folder lists it.
        """
        mine = self.get_window().get_xid() if self.get_window() else None
        try:
            if wid is None:
                subprocess.Popen(
                    terminal_command(folder, resume_id, new_window=True),
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env=clean_environment(),
                )
            elif not self._open_in(wid, folder, resume_id):
                return
            GLib.timeout_add(1500, self._return_focus, mine)
            GLib.idle_add(
                self.set_status,
                f"Claude Code {'resuming' if resume_id else 'starting'} in "
                f"{os.path.basename(folder) or folder}")
        except OSError as exc:
            GLib.idle_add(self.set_status, f"Could not open a tab: {exc}", True)
            GLib.idle_add(self._give_up_waiting, folder)

    def _open_in(self, wid: str, folder: str,
                 resume_id: str | None) -> bool:
        """Start a session as a tab of one particular window.

        Not `gnome-terminal --tab`: that cannot be aimed. Measured with focus
        confirmed on a chosen window and delays of 0, 0.5 and 1.0s, the tab
        landed in a different window every time. The window's own new-tab
        shortcut is the only thing that puts a tab where it was asked for.

        Nothing is typed until the tab is confirmed present, so a shortcut
        that silently did nothing cannot leave a command line in whatever
        window happened to be in front.
        """
        if not inject.open_tab(wid):
            GLib.idle_add(self.set_status,
                          "Could not open a tab in that terminal", True)
            return False
        if not inject.type_command(wid, shell_command(folder, resume_id)):
            GLib.idle_add(self.set_status,
                          "That terminal lost focus before it could start",
                          True)
            return False
        return True

    def _return_focus(self, xid) -> bool:
        """Put focus back on this window so Space works without a click."""
        if xid:
            inject.activate(hex(xid))
        # _refresh_once, not refresh: an idle source repeats for as long as its
        # callback returns True, and refresh() always does. This line installed
        # a permanent idle handler that rescanned the terminal as fast as the
        # main loop would allow — one per tab ever added — and that is what
        # left the window unresponsive.
        GLib.idle_add(self._refresh_once)
        return False

    # ------------------------------------------------------------ recording

    def on_key_press(self, _widget, event) -> bool:
        if Gdk.keyval_name(event.keyval) != "space":
            return False
        if self.recorder.recording or self.busy:
            return True  # key repeat while held, or a pipeline still running
        if not self.model_ready:
            self.set_status("Still loading the speech model")
            return True
        if self.selected is None:
            self.set_status("Pick a session first", problem=True)
            return True
        try:
            self.recorder.start()
        except Exception as exc:  # noqa: BLE001
            self.set_status(f"Microphone error: {exc}", problem=True)
            return True
        self._seconds = 0
        self.set_recording()
        return True

    def on_key_release(self, _widget, event) -> bool:
        if Gdk.keyval_name(event.keyval) != "space":
            return False
        if not self.recorder.recording:
            return True

        # recorder.stop() waits on the arecord process and its reader thread,
        # up to two seconds. Doing that here would freeze the window at the
        # exact moment the user lets go of the key, which reads as the app
        # hanging. Hand the whole tail of the work to the worker thread.
        self.busy = True
        self.meter.set_value(0.0)
        self.meter.get_style_context().remove_class("hot")
        self.set_status("Transcribing")
        threading.Thread(target=self._finish_recording, args=(self.selected,),
                         daemon=True).start()
        return True

    def _finish_recording(self, session) -> None:
        peak = self.recorder.peak
        wav = self.recorder.stop()

        if wav is None:
            GLib.idle_add(self._abort, "Too short — hold Space while you speak")
            return
        if peak < 0.02:
            os.remove(wav)
            # Naming the device turns a vague warning into something the user
            # can act on: a measured case here was a headset whose own mute
            # switch was on, silent even read straight from ALSA.
            GLib.idle_add(
                self._abort,
                f"No sound from {audio.label_for(self.recorder.device)} — "
                f"check its mic switch, or pick another with the mic button")
            return
        self._pipeline(wav, session)

    def _abort(self, message: str) -> bool:
        self.busy = False
        self.set_status(message, problem=True)
        return False

    def _tick_meter(self) -> bool:
        if self.recorder.recording:
            level = self.recorder.level
            self.meter.set_value(level)
            ctx = self.meter.get_style_context()
            if level > 0.75:
                ctx.add_class("hot")
            else:
                ctx.remove_class("hot")
        return True

    # ------------------------------------------------------------- pipeline

    def _pipeline(self, wav: str, session) -> None:
        romanian = english = None
        try:
            romanian = self.transcriber.transcribe(wav)
            if not romanian.strip():
                GLib.idle_add(self._done, session, None, None, "Nothing was said")
                return
            GLib.idle_add(self.set_status, "Translating")

            try:
                english = translate.translate(romanian, self.language)
                text = english
            except translate.TranslateError as exc:
                # Claude reads Romanian. Delivering the original beats losing
                # the utterance because the network blipped.
                text = f"[RO] {romanian}"
                GLib.idle_add(self.set_status,
                              f"Translation failed ({exc}) — pasting Romanian",
                              True)

            # Where the accessibility tree last saw this tab, so the jump is
            # one Alt+N rather than cycling tab by tab.
            placed = self._tab_pos.get(session.pid)
            if placed:
                candidates, index = [placed[0]], placed[1]
            else:
                window = sessions.find_window(session)
                index = None
                candidates = ([window.wid] if window else
                              [w.wid for w in sessions.candidate_windows(session)])
            error = self._deliver(text, session, candidates, index)
            GLib.idle_add(self._done, session, romanian, english, error)
        except Exception as exc:  # noqa: BLE001 - reported, never swallowed
            GLib.idle_add(self._done, session, romanian, english, str(exc))
        finally:
            if os.path.exists(wav):
                os.remove(wav)

    def _deliver(self, text: str, session, candidates: list[str],
                 tab_index: int | None = None) -> str | None:
        last = None
        for wid in candidates:
            try:
                inject.paste(text, wid, expect_titles=session.titles,
                             tab_index=tab_index)
                return None
            except inject.InjectError as exc:
                last = str(exc)
        return last or "could not find that session in any window"

    def _done(self, session, romanian, english, error) -> bool:
        self.busy = False
        _log(romanian or "", english, session.label() if session else "?", error)
        if error:
            self.set_status(f"Not delivered: {error}", problem=True)
        else:
            self.set_status(f"Pasted into {session.project} — press Enter there")
        if english or romanian:
            self.result.set_text(english or romanian)
        return False

    # --------------------------------------------------------------- status

    def set_status(self, text: str, problem: bool = False) -> bool:
        ctx = self.status.get_style_context()
        for css in ("hint", "problem", "recording"):
            ctx.remove_class(css)
        ctx.add_class("problem" if problem else "hint")
        self.status.set_text(text)
        return False

    def set_ready(self) -> None:
        ctx = self.status.get_style_context()
        for css in ("problem", "recording"):
            ctx.remove_class(css)
        ctx.add_class("hint")
        target = self.selected.display_title if self.selected else "a session"
        lang = translate.LANGUAGES[self.language]["name"]
        self.status.set_markup(
            f"Hold <span weight='bold' color='#eef1f7'>SPACE</span> · Romanian "
            f"→ {GLib.markup_escape_text(lang)} · "
            f"{GLib.markup_escape_text(target)}"
        )

    def set_recording(self) -> None:
        ctx = self.status.get_style_context()
        for css in ("hint", "problem"):
            ctx.remove_class(css)
        ctx.add_class("recording")
        self.status.set_text("Listening — release Space when you are done")


def main() -> None:
    path = setup_logs()
    log.info("=" * 30 + " rovoice starting " + "=" * 30)
    log.info("log file: %s", path)
    # WM_CLASS is what the dock matches against StartupWMClass in the .desktop
    # file. Left alone it becomes "app.py" and GNOME shows a generic icon.
    GLib.set_prgname(ICON_NAME)
    GLib.set_application_name("RoVoice")
    Gtk.Window.set_default_icon_name(ICON_NAME)

    win = RoVoice()
    win.show_all()
    Gtk.main()


if __name__ == "__main__":
    main()
