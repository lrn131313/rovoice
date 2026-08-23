"""Read the terminal windows over the accessibility bus, in a process of its own.

This runs as a separate program on purpose, and must not be imported by the
application. libatspi keeps its client-side object cache in plain hash tables
with no locking, and the connection those caches are updated from is bound to
a GMainContext — which is why atspi_set_main_context exists. Inside a GTK
application the main loop dispatches those cache updates on the main thread,
so a worker thread walking the same tree is a second, unsynchronised writer.
That corrupted the heap and glibc killed the app:

    rendered 6 sessions in 3 groups (final=False)
    malloc(): unaligned fastbin chunk detected

Here there is no GTK main loop and no second thread, so the cache has exactly
one user. A whole scan in a fresh process costs 60ms, less than the 93ms the
in-process scan cost, and a wedged accessibility bus can now be killed rather
than waited on.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import terminals  # noqa: E402


def main() -> int:
    terminals.IN_SCANNER_PROCESS = True
    found = [
        {"title": t.title, "tabs": t.tabs, "geometry": list(t.geometry)
         if t.geometry else None}
        for t in terminals.read_terminals()
    ]
    json.dump(found, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
