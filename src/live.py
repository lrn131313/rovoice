"""Which Claude Code conversations are running right now.

Every running claude process keeps ~/.claude/sessions/<pid>.json with its sessionId. A file whose pid is
gone is a leftover (a crash, a reboot); only a pid that still answers counts. Such a conversation must
not be resumed a second time: two processes would write the same transcript.
"""
from __future__ import annotations

import glob
import json
import os

SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists, it is just not ours
    return True


def ids(sessions_dir: str = SESSIONS_DIR) -> set[str]:
    """Session ids of the claude processes that are alive."""
    found: set[str] = set()
    for path in glob.glob(os.path.join(sessions_dir, "*.json")):
        try:
            with open(path) as fh:
                data = json.load(fh)
        except (OSError, json.JSONDecodeError):
            continue  # removed or half-written by a claude that is starting or exiting right now
        if not isinstance(data, dict):
            continue
        pid, session_id = data.get("pid"), data.get("sessionId")
        if isinstance(pid, int) and isinstance(session_id, str) and session_id and _alive(pid):
            found.add(session_id)
    return found
