"""One log file, because this app's failures are timing failures.

An empty session list has been reported several times and never reproduced on
demand. It is a race, and a race is only diagnosable from a record of what
happened in the moment it went wrong — not from reasoning afterwards, which is
how the last two attempts at this were made.

Launched from the desktop icon, stderr goes nowhere the user can see, so
anything printed there is lost exactly when it matters most.

Not every death is a Python one. This app was killed once by glibc with
"malloc(): unaligned fastbin chunk detected" and left nothing behind at all —
no traceback, no log line, because the process was gone before Python could
run. faulthandler is armed below so the next such death names the thread and
the line it was on.
"""

from __future__ import annotations

import faulthandler
import logging
import logging.handlers
import os
import sys

PATH = os.path.expanduser("~/.local/share/rovoice/rovoice.log")
CRASH_PATH = os.path.expanduser("~/.local/share/rovoice/crash.log")
MAX_BYTES = 512 * 1024
KEEP = 2

log = logging.getLogger("rovoice")

# Held open for the life of the process: faulthandler writes to the raw
# descriptor from a signal handler, so the file cannot be closed or rotated
# under it.
_crash_file = None


def setup(level: int = logging.INFO) -> str:
    """Send the log to a file and to stderr. Safe to call more than once."""
    if log.handlers:
        return PATH
    log.setLevel(level)
    fmt = logging.Formatter("%(asctime)s.%(msecs)03d %(levelname)-5s %(message)s",
                            datefmt="%H:%M:%S")
    try:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        to_file = logging.handlers.RotatingFileHandler(
            PATH, maxBytes=MAX_BYTES, backupCount=KEEP)
        to_file.setFormatter(fmt)
        log.addHandler(to_file)
    except OSError as exc:
        print(f"rovoice: cannot open {PATH}: {exc}", file=sys.stderr)

    to_stderr = logging.StreamHandler(sys.stderr)
    to_stderr.setFormatter(fmt)
    log.addHandler(to_stderr)

    # An exception on a worker thread otherwise vanishes, and every part of
    # this app that can hang runs on one.
    def on_thread_error(args):
        log.error("unhandled error in thread %s", args.thread_name,
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    import threading
    threading.excepthook = on_thread_error
    sys.excepthook = lambda *e: log.error("unhandled error", exc_info=e)
    catch_gtk_warnings()
    arm_crash_handler()
    return PATH


# GTK and GLib report broken state through g_warning, which PyGObject turns
# into a Python warning. The default printer says which line of Gtk.py the
# main loop was on — never which line of ours put the object in that state.
# One such warning, "g_object_unref: assertion \'G_IS_OBJECT (object)\' failed",
# was recorded 2441 times in a single run and told us nothing about where it
# came from.
#
# The warning filters are deliberately left alone. Turning them all on does
# surface more — it revealed that sessions.py reads through json.load(open(...))
# — but that one proved cosmetic (the descriptor count held at 52 over a
# minute, so CPython closes them straight away), and the noise buried the
# warnings that matter.
WARNING_STACKS = 12
_warned = [0]


def catch_gtk_warnings() -> None:
    """Log a stack for the first few GTK warnings, then just count them."""
    import traceback
    import warnings

    def show(message, category, filename, lineno, file=None, line=None):
        _warned[0] += 1
        text = f"{category.__name__}: {message}"
        if _warned[0] > WARNING_STACKS:
            log.warning("gtk warning #%d (stacks suppressed): %s",
                        _warned[0], text)
            return
        # Drop the warnings machinery itself off the top of the stack.
        stack = "".join(traceback.format_stack()[:-1])
        log.warning("gtk warning #%d: %s\nwhere it came from:\n%s",
                    _warned[0], text, stack.rstrip())

    warnings.showwarning = show


def arm_crash_handler(path: str = CRASH_PATH) -> str | None:
    """Record a stack per thread if the process is killed at the C level.

    Covers SIGSEGV, SIGABRT, SIGBUS, SIGILL and SIGFPE — a heap corruption
    detected by glibc arrives as SIGABRT. Returns the file written to, or
    None if it could not be opened, which is not worth failing to start over.
    """
    global _crash_file
    if _crash_file is not None:
        return path
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _crash_file = open(path, "a", buffering=1)
    except OSError as exc:
        log.warning("no crash handler: cannot open %s: %s", path, exc)
        return None
    faulthandler.enable(file=_crash_file, all_threads=True)
    log.info("crash handler armed, writing to %s", path)
    return path
