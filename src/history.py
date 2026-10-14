"""Past Claude Code conversations, so one can be picked and resumed.

Claude Code writes a transcript per conversation at
~/.claude/projects/<encoded-cwd>/<session-id>.jsonl, one JSON object per line.

Two things about that layout drove this module:

The encoded directory name is not a trustworthy way back to the folder.
/Users/lrn/Proiecte/PRIMKRON/CRM/dealership-companion becomes
-home-lrn-Projects-CRM-dealership-companion, and a directory whose own name
contains a dash is then indistinguishable from a nested one. The real path is
read from a "cwd" field inside the transcript instead.

Transcripts are large — 679MB across 210 files in one folder here — so only a
bounded tail is ever read, the same way sessions.py recovers a title. Reading
the tail of all 342 on this machine takes about 70ms, which is cheap enough to
do on demand but is still done on a worker thread, with `cache` so a repeat
scan skips files that have not changed.

sessions-index.json is deliberately ignored: it exists in only 2 of 48 project
folders here, and the one in the home project lists Windows paths imported
from another machine.
"""

from __future__ import annotations

import glob
import json
import os
import re
import time
from dataclasses import dataclass, field

PROJECTS_DIR = os.path.expanduser("~/.claude/projects")
TAIL_BYTES = 512 * 1024
HEAD_BYTES = 64 * 1024
UNTITLED = "Untitled conversation"
PROMPT_TITLE_CHARS = 80

MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR


@dataclass
class Conversation:
    session_id: str
    cwd: str
    title: str
    modified: float
    live: bool = False

    @property
    def project(self) -> str:
        """Short project label — the directory name, or ~ for the home dir."""
        home = os.path.expanduser("~")
        if self.cwd == home:
            return "~"
        return os.path.basename(self.cwd.rstrip("/")) or self.cwd


@dataclass
class Group:
    label: str
    cwd: str
    conversations: list = field(default_factory=list)


def _first_line(text: str) -> str:
    return " ".join(text.split())


def _read(path: str) -> tuple[str | None, str | None, str | None]:
    """Title, prompt and cwd recovered from one transcript.

    Read backwards from the end: the most recent title is the one that
    describes the conversation as it now stands.
    """
    title = prompt = cwd = None
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            tail = fh.read().decode("utf-8", "replace")
    except OSError:
        return None, None, None

    for line in reversed(tail.splitlines()):
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue  # a truncated first line of the window, or a partial write
        if not isinstance(record, dict):
            continue
        if title is None:
            value = record.get("aiTitle")
            if isinstance(value, str) and value.strip():
                title = value.strip()
        if prompt is None:
            value = record.get("lastPrompt")
            if isinstance(value, str) and value.strip():
                prompt = _first_line(value)[:PROMPT_TITLE_CHARS]
        if cwd is None:
            value = record.get("cwd")
            if isinstance(value, str) and value:
                cwd = value
        if title and cwd:
            break

    if cwd is None and size > TAIL_BYTES:
        cwd = _cwd_from_head(path)
    return title, prompt, cwd


def _cwd_from_head(path: str) -> str | None:
    """The folder, for a transcript too long for the tail to have reached it."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(HEAD_BYTES).decode("utf-8", "replace")
    except OSError:
        return None
    for line in head.splitlines():
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(record, dict) and isinstance(record.get("cwd"), str):
            return record["cwd"]
    return None


def encoded(folder: str) -> str:
    """The name Claude Code gives a working directory under ~/.claude/projects: every character but
    [a-zA-Z0-9] becomes '-'."""
    return re.sub(r"[^a-zA-Z0-9]", "-", folder)


def _load(path: str) -> Conversation | None:
    title, prompt, cwd = _read(path)
    stored_in = os.path.basename(os.path.dirname(path))
    if cwd is not None and encoded(cwd) != stored_in:
        # The conversation moved to another folder after it started (30 of 522 transcripts measured
        # 2026-10-14), so the tail holds the new folder. claude --resume finds a conversation only from
        # the folder it is stored under, which is the one it started in: the transcript's first cwd.
        first = _cwd_from_head(path)
        if first is not None and encoded(first) == stored_in:
            cwd = first
    if not cwd or not os.path.isdir(cwd):
        # claude -r has to run in the original folder. If it is gone, so is
        # any way to resume, so the conversation is not worth offering.
        return None
    try:
        modified = os.path.getmtime(path)
    except OSError:
        return None
    return Conversation(
        session_id=os.path.splitext(os.path.basename(path))[0],
        cwd=cwd,
        # An unlabelled conversation still has to be resumable, so it falls
        # back through the last prompt to a placeholder rather than vanishing.
        title=title or prompt or UNTITLED,
        modified=modified,
    )


def conversations(root: str | None = None, live_ids: set | None = None,
                  cache: dict | None = None) -> list[Conversation]:
    """Every resumable conversation, most recently written first.

    `cache` is owned by the caller and keyed by path and modification time, so
    an unchanged transcript is not read twice and a deleted one drops out on
    the next scan.
    """
    root = PROJECTS_DIR if root is None else root
    live_ids = live_ids or set()

    found: list[Conversation] = []
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")):
        try:
            stamp = os.path.getmtime(path)
        except OSError:
            continue  # removed between the glob and here

        if cache is not None:
            hit = cache.get(path)
            conversation = hit[1] if hit and hit[0] == stamp else None
            if conversation is None:
                conversation = _load(path)
                cache[path] = (stamp, conversation)
        else:
            conversation = _load(path)

        if conversation is None:
            continue
        conversation.live = conversation.session_id in live_ids
        found.append(conversation)

    if cache is not None:
        for gone in [p for p in cache if not os.path.exists(p)]:
            del cache[gone]

    found.sort(key=lambda c: c.modified, reverse=True)
    return found


def group_by_project(convs: list) -> list[Group]:
    """Conversations arranged by folder, busiest folder first."""
    buckets: dict[str, Group] = {}
    for conversation in convs:
        group = buckets.get(conversation.cwd)
        if group is None:
            group = Group(label=conversation.project, cwd=conversation.cwd)
            buckets[conversation.cwd] = group
        group.conversations.append(conversation)

    groups = list(buckets.values())
    for group in groups:
        group.conversations.sort(key=lambda c: c.modified, reverse=True)
    groups.sort(key=lambda g: g.conversations[0].modified, reverse=True)
    return groups


def folder_conversations(convs: list, folder: str) -> list:
    """What to show for a folder someone has browsed to.

    Its own conversations, and when it has none, those from the folders
    inside it. Without that fallback, browsing to ~/Projects shows an empty
    pane — measured: it holds no conversations of its own while
    ~/Proiecte/PRIMKRON/CRM/dealership-companion holds 211 — and an empty pane reads
    as a broken one rather than as "look deeper".
    """
    folder = os.path.realpath(folder)
    exact = [c for c in convs if os.path.realpath(c.cwd) == folder]
    if exact:
        return exact
    # The separator matters: without it /Users/lrn/Projects would also claim
    # /Users/lrn/Projects-old.
    inside = folder.rstrip(os.sep) + os.sep
    return [c for c in convs if os.path.realpath(c.cwd).startswith(inside)]


def relative_time(stamp: float, now: float | None = None) -> str:
    """When a conversation was last written to, as a person would say it."""
    now = time.time() if now is None else now
    delta = now - stamp

    if delta < MINUTE:
        return "just now"
    if delta < HOUR:
        return f"{int(delta // MINUTE)} min ago"
    if delta < DAY:
        return f"{int(delta // HOUR)}h ago"
    if delta < 2 * DAY:
        return "yesterday"
    if delta < 7 * DAY:
        return f"{int(delta // DAY)} days ago"

    then = time.localtime(stamp)
    month = time.strftime("%b", then)
    if then.tm_year == time.localtime(now).tm_year:
        return f"{then.tm_mday} {month}"
    return f"{then.tm_mday} {month} {then.tm_year}"


def matches(conversation, query: str) -> bool:
    """Whether a conversation answers to a search box entry.

    Searches the folder as well as the title, because a project name is often
    the only thing remembered about an older conversation.
    """
    query = query.strip().lower()
    if not query:
        return True
    return query in conversation.title.lower() or query in conversation.cwd.lower()
