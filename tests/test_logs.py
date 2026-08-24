"""The app was killed once by glibc and left nothing behind.

    rendered 6 sessions in 3 groups (final=False)
    malloc(): unaligned fastbin chunk detected

No traceback, no log line: the process was gone before Python could run. These
cover the handler that makes the next such death say where it happened.
"""

import faulthandler
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest  # noqa: E402

import logs  # noqa: E402


@pytest.fixture
def unarmed(monkeypatch):
    """Arm against a throwaway file, and hand pytest its own back after."""
    monkeypatch.setattr(logs, "_crash_file", None)
    yield
    faulthandler.enable()  # detach from the file the test is about to drop


class TestGtkWarnings:
    """A GTK warning must say where it came from, not just that it happened."""

    @pytest.fixture
    def caught(self, monkeypatch):
        import warnings as w
        monkeypatch.setattr(logs, "_warned", [0])
        monkeypatch.setattr(w, "showwarning", w._showwarning_orig
                            if hasattr(w, "_showwarning_orig") else w.showwarning)
        records = []
        monkeypatch.setattr(logs.log, "warning",
                            lambda msg, *a: records.append(msg % a))
        logs.catch_gtk_warnings()
        return records

    def test_a_warning_is_logged(self, caught):
        import warnings
        warnings.warn("something broke")
        assert len(caught) == 1
        assert "something broke" in caught[0]

    def test_it_carries_a_stack(self, caught):
        import warnings

        def the_caller():
            warnings.warn("something broke")

        the_caller()
        assert "the_caller" in caught[0]

    def test_the_category_is_named(self, caught):
        import warnings
        warnings.warn("careful", DeprecationWarning)
        assert "DeprecationWarning" in caught[0]

    def test_stacks_stop_after_a_while_but_counting_does_not(self, caught):
        """2441 stacks would bury the log; the count still has to be visible."""
        import warnings
        # Distinct messages: Python shows an identical one only once, and the
        # real GLib warnings arrive repeated, not deduplicated.
        for i in range(logs.WARNING_STACKS + 3):
            warnings.warn(f"again {i}")
        assert len(caught) == logs.WARNING_STACKS + 3
        assert "suppressed" in caught[-1]
        assert f"#{logs.WARNING_STACKS + 3}" in caught[-1]

    def test_the_filters_are_left_alone(self, monkeypatch):
        """Turning them all on floods the log with cosmetic warnings."""
        import warnings
        before = list(warnings.filters)
        monkeypatch.setattr(logs, "_warned", [0])
        logs.catch_gtk_warnings()
        assert list(warnings.filters) == before


class TestCrashHandler:
    def test_it_arms(self, tmp_path, unarmed):
        path = str(tmp_path / "crash.log")
        assert logs.arm_crash_handler(path) == path
        assert faulthandler.is_enabled()

    def test_it_creates_the_directory_it_needs(self, tmp_path, unarmed):
        path = str(tmp_path / "made" / "up" / "crash.log")
        assert logs.arm_crash_handler(path) == path
        assert os.path.isfile(path)

    def test_the_file_stays_open(self, tmp_path, unarmed):
        """It is written from a signal handler, so it cannot be closed."""
        logs.arm_crash_handler(str(tmp_path / "crash.log"))
        assert logs._crash_file is not None
        assert not logs._crash_file.closed

    def test_arming_twice_keeps_one_file(self, tmp_path, unarmed):
        path = str(tmp_path / "crash.log")
        logs.arm_crash_handler(path)
        first = logs._crash_file
        logs.arm_crash_handler(str(tmp_path / "other.log"))
        assert logs._crash_file is first

    def test_a_path_it_cannot_open_does_not_stop_the_app(self, unarmed):
        assert logs.arm_crash_handler("/proc/nope/crash.log") is None

    def test_it_appends_rather_than_truncating(self, tmp_path, unarmed):
        """An earlier crash must survive the restart that follows it."""
        path = str(tmp_path / "crash.log")
        with open(path, "w") as fh:
            fh.write("an earlier crash\n")
        logs.arm_crash_handler(path)
        assert "an earlier crash" in open(path).read()

    def test_the_default_path_sits_beside_the_log(self):
        assert os.path.dirname(logs.CRASH_PATH) == os.path.dirname(logs.PATH)
