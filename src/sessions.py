"""Discover live Claude Code sessions and locate the windows showing them.

Claude Code registers every running session in ~/.claude/sessions/<pid>.json.
That file carries the session name, its working directory, and a live status
field. The window title Claude Code sets is either that name or the aiTitle
recorded in the session transcript, prefixed with a status glyph.

Matching titles is what lets us confirm which session a terminal window is
currently showing. gnome-terminal shares one process across every window and
tab, so the title is the only handle available.
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
from dataclasses import dataclass, field

SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")
PROJECTS_DIR = os.path.expanduser("~/.claude/projects")

# Claude Code prefixes the terminal title with a status glyph that changes as
# the session works. It is not part of the title.
_GLYPHS = "◑◐◒◓●○✳✻✽*·⏳✓✔⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
_GLYPH_RE = re.compile(rf"^[{_GLYPHS}\s]+")

# Until a session has a name of its own or a conversation to derive one from,
# Claude Code titles its tab with this instead. Measured: a tab opened in a
# fresh folder still read "Claude Code" 16 seconds later, while the registry
# already called the session lrn-37 — so a brand new session matched no tab at
# all and landed in "Not located", unreachable for dictation.
PLACEHOLDER_TITLE = "Claude Code"


def strip_glyph(title: str) -> str:
    return _GLYPH_RE.sub("", title).strip()


@dataclass
class Session:
    pid: int
    session_id: str
    name: str
    cwd: str
    status: str
    ai_title: str | None = None
    name_source: str | None = None

    @property
    def project(self) -> str:
        """Short project label — the directory name, or ~ for the home dir."""
        home = os.path.expanduser("~")
        if self.cwd == home:
            return "~"
        return os.path.basename(self.cwd.rstrip("/")) or self.cwd

    @property
    def display_title(self) -> str:
        """Exactly what this session's terminal tab shows.

        Claude Code derives a placeholder name (lrn-6c, lrn-d3) when the user
        has not named the session, and in that case titles the terminal with
        the conversation's aiTitle instead. A name the user chose wins over
        aiTitle. Showing anything else makes the app's list impossible to match
        against the tab bar.
        """
        if self.name and self.name_source != "derived":
            return self.name
        return self.ai_title or self.name

    @property
    def untitled(self) -> bool:
        """No name of its own and no conversation yet to derive one from.

        Such a session shows PLACEHOLDER_TITLE on its tab. A session the user
        named is titled with that name straight away, so this deliberately
        excludes it: letting a named session answer to the placeholder would
        let it claim an unrelated new tab.
        """
        return not self.ai_title and self.name_source == "derived"

    @property
    def titles(self) -> list[str]:
        """Titles this session may be displaying, most likely first."""
        out = [self.display_title]
        for extra in (self.ai_title, self.name):
            if extra and extra not in out:
                out.append(extra)
        if self.untitled:
            out.append(PLACEHOLDER_TITLE)
        return [t for t in out if t]

    def label(self) -> str:
        return f"{self.project} — {self.display_title}"


@dataclass
class Window:
    wid: str
    title: str
    pid: int = 0

    @property
    def clean_title(self) -> str:
        return strip_glyph(self.title)


def _alive(pid: int) -> bool:
    return os.path.exists(f"/proc/{pid}")


def in_foreground(pid: int) -> bool:
    """Whether this process owns its terminal's keyboard.

    A session suspended with Ctrl+Z, or left running in the background, stays
    alive and stays registered, but cannot receive a single keystroke. Offering
    it as a paste target is offering something that silently cannot work — and
    it shows up as a phantom duplicate when a replacement session was started
    in the same tab.

    Note this is about process groups, not tabs. Each tab has its own pts, and
    the session in it remains its foreground group even while another tab is
    on screen, so background tabs are unaffected.
    """
    try:
        with open(f"/proc/{pid}/stat") as fh:
            # Fields after the "(comm)" field: state, ppid, pgrp, session,
            # tty_nr, tpgid. comm can contain spaces and brackets, so split
            # on the last closing parenthesis rather than by whitespace.
            fields = fh.read().rsplit(") ", 1)[1].split()
        return int(fields[2]) == int(fields[5])
    except (OSError, IndexError, ValueError):
        return True  # unreadable: keep it rather than hide a real session


def _ai_title(session_id: str) -> str | None:
    """Last aiTitle recorded in the session transcript, if any.

    Transcripts are append-only JSONL and can be large, so read backwards from
    the end rather than parsing the whole file.
    """
    matches = glob.glob(os.path.join(PROJECTS_DIR, "*", f"{session_id}.jsonl"))
    if not matches:
        return None
    try:
        with open(matches[0], "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            chunk = min(size, 512 * 1024)
            fh.seek(size - chunk)
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return None

    for line in reversed(tail.splitlines()):
        if '"aiTitle"' not in line:
            continue
        try:
            value = json.loads(line).get("aiTitle")
        except json.JSONDecodeError:
            continue
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def live_sessions(exclude_pid: int | None = None,
                  foreground_only: bool = True) -> list[Session]:
    """Interactive Claude Code sessions that can actually receive text.

    Suspended sessions are excluded by default: they stay registered after a
    Ctrl+Z and appear as duplicates of whatever replaced them in the same tab,
    while being unable to accept a single keystroke.
    """
    found: list[tuple[int, Session]] = []
    for path in glob.glob(os.path.join(SESSIONS_DIR, "*.json")):
        try:
            data = json.load(open(path))
        except (json.JSONDecodeError, OSError):
            continue

        pid = data.get("pid")
        if not isinstance(pid, int) or not _alive(pid):
            continue
        if pid == exclude_pid or data.get("kind") != "interactive":
            continue
        if foreground_only and not in_foreground(pid):
            continue

        session_id = data.get("sessionId", "")
        found.append((
            data.get("startedAt", 0),
            Session(
                pid=pid,
                session_id=session_id,
                name=data.get("name") or f"pid {pid}",
                cwd=data.get("cwd") or "?",
                status=data.get("status") or "unknown",
                ai_title=_ai_title(session_id) if session_id else None,
                name_source=data.get("nameSource"),
            ),
        ))

    found.sort(key=lambda pair: pair[0], reverse=True)
    return [session for _, session in found]


def windows() -> list[Window]:
    """Every window the window manager knows about."""
    try:
        raw = subprocess.run(
            ["wmctrl", "-lp"], capture_output=True, text=True, timeout=5
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return []

    out = []
    for line in raw.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        try:
            pid = int(parts[2])
        except ValueError:
            pid = 0
        out.append(Window(wid=parts[0], title=parts[4] if len(parts) > 4 else "",
                          pid=pid))
    return out


def _ppid(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/stat") as fh:
            # comm can contain spaces and parentheses; ppid is the field after
            # the closing paren and the state character.
            after = fh.read().rsplit(")", 1)[1].split()
        return int(after[1])
    except (OSError, IndexError, ValueError):
        return None


def terminal_pid(session: Session, max_depth: int = 12) -> int | None:
    """The terminal emulator process hosting this session.

    Walks the parent chain from the claude process. gnome-terminal-server owns
    every window and tab, so this is what links a session to its windows.
    """
    pid = _ppid(session.pid)
    for _ in range(max_depth):
        if pid is None or pid <= 1:
            return None
        try:
            comm = open(f"/proc/{pid}/comm").read().strip()
        except OSError:
            return None
        if "terminal" in comm or comm in ("konsole", "kitty", "alacritty",
                                          "wezterm-gui", "xterm", "ghostty"):
            return pid
        pid = _ppid(pid)
    return None


STATE_DIR = os.path.expanduser("~/.local/state/rovoice")
WINDOW_MAP = os.path.join(STATE_DIR, "window-map.json")


class WindowMap:
    """Remembers which window each session lives in.

    gnome-terminal-server owns every window and tab as one process, so a
    session cannot be attributed to a window by inspecting it. The mapping is
    instead learned: whenever a session is observed as the front tab of a
    window, that pairing is recorded and persisted. Switching between tabs
    while working fills the map in on its own; scan_window() forces it.
    """

    def __init__(self) -> None:
        self._map: dict[str, str] = {}
        self.load()

    def load(self) -> None:
        try:
            with open(WINDOW_MAP) as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                self._map = {k: v for k, v in data.items() if isinstance(v, str)}
        except (OSError, json.JSONDecodeError):
            self._map = {}

    def save(self) -> None:
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(WINDOW_MAP, "w") as fh:
                json.dump(self._map, fh, indent=2)
        except OSError:
            pass

    def get(self, session: Session) -> str | None:
        return self._map.get(session.session_id)

    def remember(self, session: Session, wid: str) -> bool:
        """Record a session/window pairing. True if this was new information."""
        if self._map.get(session.session_id) == wid:
            return False
        self._map[session.session_id] = wid
        self.save()
        return True

    def observe(self, sess: list[Session], wins: list[Window]) -> bool:
        """Learn from whatever happens to be visible right now."""
        by_title: dict[str, Window] = {}
        for window in wins:
            by_title.setdefault(window.clean_title, window)

        changed = False
        for session in sess:
            for title in session.titles:
                window = by_title.get(title)
                if window is not None:
                    changed |= self.remember(session, window.wid)
                    break
        return changed

    def forget_missing(self, wins: list[Window]) -> None:
        live = {w.wid for w in wins}
        stale = [k for k, v in self._map.items() if v not in live]
        for key in stale:
            del self._map[key]
        if stale:
            self.save()


def group_by_window(
    sess: list[Session], wins: list[Window], wmap: WindowMap
) -> list[tuple[str, str | None, list[Session]]]:
    """Sessions arranged as (window title, window id, sessions).

    Sessions whose window is not yet known are collected under a final group
    with no window id, so they stay selectable rather than disappearing.
    """
    titles = {w.wid: w.clean_title for w in wins}
    buckets: dict[str, list[Session]] = {}
    unknown: list[Session] = []

    for session in sess:
        wid = wmap.get(session)
        if wid and wid in titles:
            buckets.setdefault(wid, []).append(session)
        else:
            unknown.append(session)

    groups = [(titles[wid], wid, members) for wid, members in buckets.items()]
    groups.sort(key=lambda g: g[0].lower())
    if unknown:
        groups.append(("Not located yet", None, unknown))
    return groups


def candidate_windows(session: Session, wins: list[Window] | None = None) -> list[Window]:
    """Windows that could contain this session, in a background tab or not.

    Restricted to the terminal emulator actually hosting the session. Without
    this restriction a fallback search would activate unrelated applications
    and send them tab-switch keystrokes — in a browser that means flipping
    through the user's tabs.
    """
    host = terminal_pid(session)
    if host is None:
        return []
    return [w for w in (wins if wins is not None else windows()) if w.pid == host]


def find_window(session: Session, wins: list[Window] | None = None) -> Window | None:
    """The window currently displaying this session, if one is.

    Returns None when the session sits in a background tab — its title is not
    the window's title then, and pasting would hit whichever session is
    actually in front. Callers must treat None as "do not paste".
    """
    candidates = session.titles
    if not candidates:
        return None

    for window in wins if wins is not None else windows():
        if window.clean_title in candidates:
            return window
    return None
