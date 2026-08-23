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
