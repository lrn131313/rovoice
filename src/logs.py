"""One log file, because this app's failures are timing failures.

An empty session list has been reported several times and never reproduced on
demand. It is a race, and a race is only diagnosable from a record of what
happened in the moment it went wrong — not from reasoning afterwards, which is
how the last two attempts at this were made.

Launched from the desktop icon, stderr goes nowhere the user can see, so
anything printed there is lost exactly when it matters most.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
import sys

PATH = os.path.expanduser("~/.local/share/rovoice/rovoice.log")
MAX_BYTES = 512 * 1024
KEEP = 2

log = logging.getLogger("rovoice")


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
    return PATH
