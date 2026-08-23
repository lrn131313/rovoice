"""One unresponsive application must not stall the terminal scan.

Measured on this machine: one frozen process made the scan take 15.0s at the
library defaults and 447ms once both timeouts were set, and a real 13.1s stall
was recorded in the log while the window sat ungrouped.
"""

import os
import sys
import types

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import terminals  # noqa: E402


class FakeAtspi:
    def __init__(self):
        self.timeouts = []
        self.inited = False

    def init(self):
        self.inited = True

    def set_timeout(self, val, startup_time):
        self.timeouts.append((val, startup_time))


def install(monkeypatch, atspi):
    """Put a stand-in Atspi where _load_atspi's import will find it."""
    repository = types.ModuleType("gi.repository")
    repository.Atspi = atspi
    gi = types.ModuleType("gi")
    gi.require_version = lambda *a: None
    gi.repository = repository
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", repository)
    monkeypatch.setattr(terminals, "_atspi", None)


class TestCallTimeout:
    def test_the_timeout_is_set_when_atspi_loads(self, monkeypatch):
        atspi = FakeAtspi()
        install(monkeypatch, atspi)
        assert terminals._load_atspi() is atspi
        assert atspi.timeouts == [(terminals.METHOD_TIMEOUT_MS,
                           terminals.STARTUP_TIMEOUT_MS)]

    def test_both_are_short_enough_to_keep_a_two_second_scan_moving(self):
        assert terminals.METHOD_TIMEOUT_MS <= 500
        # The one that actually governs first contact with a frozen process:
        # left at the library default of 15000 the scan took 15.0s.
        assert terminals.STARTUP_TIMEOUT_MS <= 500

    def test_it_clears_the_slowest_healthy_reply(self):
        """gnome-shell answers in ~35ms; the bound must not cut that off."""
        assert terminals.METHOD_TIMEOUT_MS >= 200
        assert terminals.STARTUP_TIMEOUT_MS >= 200

    def test_the_timeout_is_set_before_anything_is_asked(self, monkeypatch):
        """A question asked before the bound is in place can still stall."""
        order = []
        atspi = FakeAtspi()
        atspi.set_timeout = lambda v, s: order.append("timeout")
        atspi.get_desktop = lambda n: order.append("asked")
        install(monkeypatch, atspi)
        loaded = terminals._load_atspi()
        loaded.get_desktop(0)
        assert order == ["timeout", "asked"]

    def test_atspi_is_loaded_once(self, monkeypatch):
        atspi = FakeAtspi()
        install(monkeypatch, atspi)
        terminals._load_atspi()
        terminals._load_atspi()
        assert len(atspi.timeouts) == 1

    def test_a_missing_atspi_is_not_an_error(self, monkeypatch):
        """Without the accessibility bus the app must still run, ungrouped."""
        gi = types.ModuleType("gi")
        gi.require_version = lambda *a: (_ for _ in ()).throw(ValueError("no"))
        monkeypatch.setitem(sys.modules, "gi", gi)
        monkeypatch.setattr(terminals, "_atspi", None)
        assert terminals._load_atspi() is None
        assert terminals.read_terminals() == []
