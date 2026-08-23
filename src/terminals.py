"""Read terminal windows and their tabs without disturbing them.

gnome-terminal exposes no read API for its tabs, and cycling them with
keystrokes both steals focus and is visible. The accessibility tree does
expose them, read-only, so the tab layout can be built silently:

    frame '◑ Romanian voice…'
        page tab '✳ dev server'
        page tab '◑ MAIN'
        page tab '◑ Romanian voice…'

Deliberately read-only. gnome-terminal's write-side D-Bus interface
(Factory0.CreateInstance, Terminal0.Exec, the window `new-terminal` action)
crashed gnome-terminal-server during development, taking every window and
every Claude Code session in them down at once — one process owns them all.
New terminals are launched through the ordinary command line instead.

Finding the terminal among the applications on the bus means asking each one
its name, and every such question is a blocking D-Bus call to that process.
Left at the library defaults, one unresponsive application stalls the whole
scan: measured here at 15.0s against a deliberately frozen tray applet, and
seen in the wild as a 13.1s scan that left the window ungrouped. The two
timeouts below bound it. Both are needed — the first question put to a process
that has stopped answering is charged against the startup timeout, not the
method one, so lowering only the latter changed nothing:

    set_timeout(400, 15000) -> 15006ms      set_timeout(400, 800) ->  807ms
    set_timeout(400,   400) ->   447ms      healthy desktop       ->   45ms

The terminal was still found in every one of those runs. A process that really
is mid-startup can be missed, which costs nothing: the scan repeats every two
seconds and picks it up on the next pass.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field

from sessions import strip_glyph

METHOD_TIMEOUT_MS = 400
STARTUP_TIMEOUT_MS = 400

_atspi = None


def _load_atspi():
    global _atspi
    if _atspi is None:
        try:
            import gi

            gi.require_version("Atspi", "2.0")
            from gi.repository import Atspi

            Atspi.init()
            # Well clear of the slowest healthy reply seen here (gnome-shell,
            # 35ms) while still cutting off a process that has stopped
            # answering.
            Atspi.set_timeout(METHOD_TIMEOUT_MS, STARTUP_TIMEOUT_MS)
            _atspi = Atspi
        except (ImportError, ValueError, RuntimeError):
            _atspi = False
    return _atspi or None


@dataclass
class TerminalWindow:
    """A terminal window and the tab titles it holds, glyphs stripped."""

    title: str
    tabs: list[str] = field(default_factory=list)
    wid: str | None = None
    geometry: tuple[int, int, int, int] | None = None


def _find_tab_list(node, atspi, depth: int = 0):
    if depth > 6:
        return None
    try:
        count = node.get_child_count()
    except Exception:  # noqa: BLE001 - accessibility nodes vanish mid-walk
        return None
    for index in range(min(count, 40)):
        try:
            child = node.get_child_at_index(index)
            role = child.get_role_name()
        except Exception:  # noqa: BLE001
            continue
        if role == "page tab list":
            return child
        found = _find_tab_list(child, atspi, depth + 1)
        if found is not None:
            return found
    return None


def read_terminals() -> list[TerminalWindow]:
    """Every terminal window with its tab titles. Empty if AT-SPI is absent."""
    atspi = _load_atspi()
    if atspi is None:
        return []

    try:
        desktop = atspi.get_desktop(0)
        app_count = desktop.get_child_count()
    except Exception:  # noqa: BLE001
        return []

    out: list[TerminalWindow] = []
    for i in range(app_count):
        try:
            app = desktop.get_child_at_index(i)
            name = (app.get_name() or "").lower()
        except Exception:  # noqa: BLE001
            continue
        if "terminal" not in name:
            continue

        try:
            frames = app.get_child_count()
        except Exception:  # noqa: BLE001
            continue

        for f in range(frames):
            try:
                frame = app.get_child_at_index(f)
                if frame.get_role_name() != "frame":
                    continue
                title = strip_glyph(frame.get_name() or "")
            except Exception:  # noqa: BLE001
                continue

            tab_list = _find_tab_list(frame, atspi)
            tabs: list[str] = []
            if tab_list is not None:
                try:
                    for t in range(tab_list.get_child_count()):
                        label = strip_glyph(tab_list.get_child_at_index(t).get_name() or "")
                        if label:
                            tabs.append(label)
                except Exception:  # noqa: BLE001
                    pass
            if not tabs and title:
                tabs = [title]  # single-tab windows expose an unnamed tab

            geometry = None
            try:
                extents = frame.get_extents(atspi.CoordType.SCREEN)
                geometry = (extents.x, extents.y, extents.width, extents.height)
            except Exception:  # noqa: BLE001
                pass

            out.append(TerminalWindow(title=title, tabs=tabs, geometry=geometry))
    return out


def _x_windows() -> list[tuple[str, str, tuple[int, int, int, int]]]:
    """(id, title, geometry) for every window, used to match AT-SPI frames."""
    try:
        raw = subprocess.run(["wmctrl", "-lG"], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for line in raw.splitlines():
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        try:
            geom = (int(parts[2]), int(parts[3]), int(parts[4]), int(parts[5]))
        except ValueError:
            continue
        out.append((parts[0], strip_glyph(parts[7]), geom))
    return out


def attach_window_ids(terminals: list[TerminalWindow]) -> list[TerminalWindow]:
    """Pair accessibility frames with X window ids.

    Titles match in the common case. Geometry is the fallback, because two
    windows can legitimately show the same title when the same session name
    appears in both.
    """
    windows = _x_windows()
    used: set[str] = set()

    for terminal in terminals:
        match = next((w for w in windows
                      if w[1] == terminal.title and w[0] not in used), None)
        if match is None and terminal.geometry is not None:
            tx, ty, tw, th = terminal.geometry
            match = next(
                (w for w in windows
                 if w[0] not in used
                 and abs(w[2][2] - tw) <= 4 and abs(w[2][3] - th) <= 4
                 and abs(w[2][0] - tx) <= 40 and abs(w[2][1] - ty) <= 40),
                None,
            )
        if match is not None:
            terminal.wid = match[0]
            used.add(match[0])
    return terminals


def layout() -> list[TerminalWindow]:
    """Terminal windows with tabs and window ids, ready to group sessions by."""
    return attach_window_ids(read_terminals())
