"""The accessibility scan: kept out of the application's own process, and bounded.

Two separate faults were found here. The app was killed outright by glibc —

    rendered 6 sessions in 3 groups (final=False)
    malloc(): unaligned fastbin chunk detected

— because libatspi's object cache was being read from a worker thread while
the GTK main loop dispatched updates to it on the main thread, with no locking
anywhere. And one unresponsive application made a scan take 15.0s at the
library defaults, against 447ms once both timeouts were set.
"""

import json

import os
import sys
import types

import pytest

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
        monkeypatch.setattr(terminals, "IN_SCANNER_PROCESS", True)
        assert terminals._load_atspi() is None
        assert terminals.read_terminals() == []


class TestKeptOutOfTheApplication:
    """The bus is read in a process of its own; see src/atspi_scan.py."""

    def test_reading_it_in_process_is_refused(self):
        """It does not fail when misused, it corrupts the heap. So refuse."""
        assert terminals.IN_SCANNER_PROCESS is False
        with pytest.raises(RuntimeError):
            terminals.read_terminals()

    def test_the_scanner_is_a_program_that_exists(self):
        assert os.path.basename(terminals.SCANNER) == "atspi_scan.py"
        assert os.path.isfile(terminals.SCANNER)

    def test_the_scan_runs_it_as_a_separate_process(self, monkeypatch):
        seen = {}

        def fake_run(argv, **kwargs):
            seen["argv"] = argv
            seen["timeout"] = kwargs.get("timeout")
            return types.SimpleNamespace(returncode=0, stdout="[]")

        monkeypatch.setattr(terminals.subprocess, "run", fake_run)
        terminals.scan()
        assert seen["argv"] == [sys.executable, terminals.SCANNER]
        assert seen["timeout"] == terminals.SCAN_TIMEOUT_S

    def test_a_wedged_scanner_is_killed_not_waited_on(self, monkeypatch):
        def fake_run(argv, **kwargs):
            raise terminals.subprocess.TimeoutExpired(argv, kwargs["timeout"])

        monkeypatch.setattr(terminals.subprocess, "run", fake_run)
        assert terminals.scan() == []

    def test_a_scanner_that_fails_leaves_the_app_running(self, monkeypatch):
        monkeypatch.setattr(terminals.subprocess, "run",
                            lambda *a, **k: types.SimpleNamespace(
                                returncode=1, stdout=""))
        assert terminals.scan() == []

    def test_a_missing_python_leaves_the_app_running(self, monkeypatch):
        def fake_run(*a, **k):
            raise OSError("no such file")

        monkeypatch.setattr(terminals.subprocess, "run", fake_run)
        assert terminals.scan() == []


class TestParsingWhatTheScannerSays:
    def test_a_window_survives_the_round_trip(self):
        text = json.dumps([{"title": "MAIN", "tabs": ["dev server", "MAIN"],
                            "geometry": [10, 20, 800, 600]}])
        found = terminals.parse_scan(text)
        assert len(found) == 1
        assert found[0].title == "MAIN"
        assert found[0].tabs == ["dev server", "MAIN"]
        assert found[0].geometry == (10, 20, 800, 600)

    def test_a_window_without_geometry_is_kept(self):
        """Geometry is only the fallback for matching; a title alone works."""
        found = terminals.parse_scan(
            json.dumps([{"title": "MAIN", "tabs": [], "geometry": None}]))
        assert found[0].geometry is None

    def test_nothing_at_all_is_not_an_error(self):
        assert terminals.parse_scan("[]") == []

    def test_garbage_yields_nothing_rather_than_raising(self):
        """The caller keeps the previous layout, which is usually right."""
        for text in ("", "not json", "null", '{"a": 1}', "[1, 2, 3]"):
            assert terminals.parse_scan(text) == []

    def test_a_record_missing_its_title_is_skipped(self):
        text = json.dumps([{"tabs": ["x"]}, {"title": "MAIN", "tabs": []}])
        assert [t.title for t in terminals.parse_scan(text)] == ["MAIN"]

    def test_a_malformed_geometry_is_dropped_not_fatal(self):
        text = json.dumps([{"title": "MAIN", "tabs": [], "geometry": [1, 2]}])
        assert terminals.parse_scan(text)[0].geometry is None
