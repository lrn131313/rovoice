"""Deliver text into a specific Claude Code session's prompt, unsent.

Three facts drive the implementation, all established by testing on this
machine rather than assumed:

1. VTE ignores synthetic events addressed to an unfocused window
   (`xdotool --window`), so the target must genuinely hold focus.
2. Terminal shortcuts are user-configurable and this user has changed them —
   paste is Ctrl+V, not the GNOME default Ctrl+Shift+V. Bindings are read from
   gsettings at runtime; hardcoding defaults silently does nothing.
3. Tab switching via Ctrl+Page_Down works, and the window title follows the
   active tab. That is what makes background tabs reachable.

Every keystroke is preceded by a focus check. An unverified keystroke lands in
whatever window happens to be in front, which during development meant firing
commands into an unrelated terminal.

Nothing here presses Enter.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time

import sessions

KEYBIND_SCHEMA = (
    "org.gnome.Terminal.Legacy.Keybindings:"
    "/org/gnome/terminal/legacy/keybindings/"
)
ACTIVATE_TIMEOUT_S = 2.0
CLIPBOARD_RESTORE_DELAY_S = 1.5
MAX_TABS = 12

_ACCEL_MODS = {
    "primary": "ctrl", "control": "ctrl", "ctrl": "ctrl",
    "shift": "shift", "alt": "alt", "super": "super", "meta": "alt",
}


class InjectError(RuntimeError):
    """Text could not be delivered. Never raised once a paste has happened."""


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=10, **kw)


def accel_to_xdotool(accel: str) -> str | None:
    """Convert a GTK accelerator ('<Primary>v') to xdotool syntax ('ctrl+v')."""
    if not accel or accel == "disabled":
        return None
    mods = [_ACCEL_MODS[m.lower()] for m in re.findall(r"<([^>]+)>", accel)
            if m.lower() in _ACCEL_MODS]
    key = re.sub(r"<[^>]+>", "", accel).strip()
    if not key:
        return None
    if len(key) == 1:
        key = key.lower()
    return "+".join([*dict.fromkeys(mods), key])


def terminal_bindings() -> dict[str, str]:
    """The user's configured terminal shortcuts, in xdotool syntax."""
    defaults = {"paste": "ctrl+shift+v", "next-tab": "ctrl+Page_Down",
                "new-tab": "ctrl+shift+t"}
    try:
        raw = _run(["gsettings", "list-recursively", KEYBIND_SCHEMA]).stdout
    except (OSError, subprocess.SubprocessError):
        return defaults

    out = dict(defaults)
    for line in raw.splitlines():
        parts = line.split(None, 2)
        if len(parts) != 3:
            continue
        action, accel = parts[1], parts[2].strip().strip("'")
        if action in ("paste", "next-tab", "new-tab"):
            converted = accel_to_xdotool(accel)
            if converted:
                out[action] = converted
    return out


def tab_count(wid: str) -> int:
    """How many tabs a window has, or -1 if it is not there."""
    import terminals  # local: only this path needs the accessibility reader

    for window in terminals.layout():
        if window.wid == wid:
            return len(window.tabs)
    return -1


def open_tab(wid: str, bindings: dict | None = None,
             timeout_s: float = 5.0) -> bool:
    """Open a tab in one specific window.

    `gnome-terminal --tab` cannot be aimed. Measured: with focus confirmed on
    a chosen window, and with delays of 0, 0.5 and 1.0s after activating it,
    the tab landed in a different window every single time. The server picks
    the window itself and ignores which one is in front.

    The window's own new-tab shortcut is the thing that does what it says, so
    that is what is used. Returns only once the tab is actually visible in
    that window, because the caller then types into it and must never do so
    on faith.
    """
    bindings = bindings or terminal_bindings()
    before = tab_count(wid)
    if before < 0 or not activate(wid):
        return False

    _send(bindings["new-tab"], wid)
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if tab_count(wid) > before:
            return True
        time.sleep(0.1)
    return False


def type_command(wid: str, text: str) -> bool:
    """Type a command into the front tab of `wid` and run it.

    Refuses unless that window still holds focus: typing a command line into
    whatever happens to be in front is how text ends up somewhere it should
    never have gone.
    """
    if _active() != _wid_int(wid):
        return False
    try:
        _run(["xdotool", "type", "--clearmodifiers", "--delay", "12", text])
        _run(["xdotool", "key", "--clearmodifiers", "Return"])
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def _wid_int(wid: str) -> int:
    return int(wid, 16) if wid.startswith("0x") else int(wid)


def _active() -> int | None:
    try:
        out = _run(["xdotool", "getactivewindow"]).stdout.strip()
        return int(out) if out else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def window_title(wid: str) -> str:
    """The window's title with Claude Code's status glyph removed.

    Claude Code prefixes the terminal title with a spinner glyph that changes
    as the session works, so a raw title never equals a stored one. Comparing
    raw titles here silently defeated every tab match: the correct tab was
    cycled past unrecognised.
    """
    try:
        raw = _run(["xdotool", "getwindowname", str(_wid_int(wid))]).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return sessions.strip_glyph(raw)


def _clipboard_get() -> str | None:
    try:
        proc = _run(["xclip", "-selection", "clipboard", "-o"])
        return proc.stdout if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _clipboard_set(text: str) -> None:
    try:
        subprocess.run(["xclip", "-selection", "clipboard", "-i"],
                       input=text, text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InjectError(f"could not write to clipboard: {exc}") from exc


def _restore_clipboard_later(previous: str | None) -> None:
    """Hand the clipboard back once the paste has been consumed."""
    if previous is None:
        return

    def restore():
        time.sleep(CLIPBOARD_RESTORE_DELAY_S)
        try:
            _clipboard_set(previous)
        except InjectError:
            pass

    threading.Thread(target=restore, daemon=True).start()


def activate(wid: str) -> bool:
    """Focus a window and confirm it took. False means: send no keystrokes."""
    target = _wid_int(wid)
    try:
        _run(["xdotool", "windowactivate", "--sync", str(target)])
    except (OSError, subprocess.SubprocessError):
        return False

    deadline = time.time() + ACTIVATE_TIMEOUT_S
    while time.time() < deadline:
        if _active() == target:
            return True
        time.sleep(0.05)
    return False


def _send(keys: str, wid: str) -> None:
    """Send a keystroke, but only while the intended window still has focus."""
    if _active() != _wid_int(wid):
        raise InjectError("focus left the target window — keystroke withheld")
    _run(["xdotool", "key", "--clearmodifiers", keys])


def bring_tab_to_front(wid: str, wanted: list[str], bindings=None,
                       tab_index: int | None = None) -> bool:
    """Put one of `wanted` titles in front, as directly as possible.

    With `tab_index` (0-based, from the accessibility tree) a single Alt+N
    jumps straight there. Without it the tabs are cycled one at a time, which
    costs ~0.18s per tab and is noticeably slow in a window with several.

    Returns to wherever it started if no tab matches, so a failed search does
    not leave the terminal on a different tab than the user left it.
    """
    if window_title(wid) in wanted:
        return True

    bindings = bindings or terminal_bindings()

    # Alt+1..9 is a stock gnome-terminal binding for "switch to tab N".
    if tab_index is not None and 0 <= tab_index < 9:
        _send(f"alt+{tab_index + 1}", wid)
        time.sleep(0.12)
        if window_title(wid) in wanted:
            return True
        # Fall through: the index was stale, so search properly.

    start = window_title(wid)
    for _ in range(MAX_TABS):
        _send(bindings["next-tab"], wid)
        time.sleep(0.14)
        current = window_title(wid)
        if current in wanted:
            return True
        if current == start:
            break
    return False


def scan_tabs(wid: str, bindings=None) -> list[str]:
    """Every tab title in a window, leaving the original tab in front.

    Used to discover which sessions live in which window. gnome-terminal has
    no API for this, so the tabs are cycled and their titles read. Visible, so
    it runs only when the user asks for it.
    """
    bindings = bindings or terminal_bindings()
    if not activate(wid):
        raise InjectError(f"could not focus window {wid}")

    start = window_title(wid)
    seen = [start]
    for _ in range(MAX_TABS):
        _send(bindings["next-tab"], wid)
        time.sleep(0.18)
        current = window_title(wid)
        if current == start:
            break
        if current not in seen:
            seen.append(current)
    return seen


def paste(text: str, wid: str, expect_titles: list[str] | None = None,
          tab_index: int | None = None) -> None:
    """Paste text into a session's prompt. Raises InjectError if it cannot.

    `expect_titles` names the titles the target session may display. When
    given, the correct tab is brought to the front first and the title is
    re-checked immediately before pasting — so text never lands in a session
    the user did not choose. `tab_index` makes that jump direct.
    """
    if not text.strip():
        raise InjectError("refusing to paste empty text")

    bindings = terminal_bindings()

    if not activate(wid):
        raise InjectError(f"could not focus window {wid} — no keystrokes sent")

    if expect_titles:
        if not bring_tab_to_front(wid, expect_titles, bindings, tab_index):
            raise InjectError(
                "target session is not in any tab of this window — nothing pasted"
            )
        if window_title(wid) not in expect_titles:
            raise InjectError("target session moved out of view — nothing pasted")

    previous = _clipboard_get()
    _clipboard_set(text)
    try:
        _send(bindings["paste"], wid)
    except InjectError:
        _restore_clipboard_later(previous)
        raise
    _restore_clipboard_later(previous)
