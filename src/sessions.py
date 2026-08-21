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

    @property
    def project(self) -> str:
        """Short project label — the directory name, or ~ for the home dir."""
        home = os.path.expanduser("~")
        if self.cwd == home:
            return "~"
        return os.path.basename(self.cwd.rstrip("/")) or self.cwd

    @property
    def titles(self) -> list[str]:
        """Titles this session may be displaying, most specific first."""
        out = []
        if self.ai_title:
            out.append(self.ai_title)
        if self.name and self.name not in out:
            out.append(self.name)
        return out

    def label(self) -> str:
        topic = self.ai_title or self.name
        return f"{self.project} — {topic}" if topic != self.project else self.project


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


def live_sessions(exclude_pid: int | None = None) -> list[Session]:
    """Every running interactive Claude Code session, newest first."""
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
