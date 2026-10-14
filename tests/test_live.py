import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import live  # noqa: E402


def dead_pid():
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid  # reaped: nothing answers to it any more


def test_only_sessions_whose_process_answers_count(tmp_path):
    (tmp_path / "1.json").write_text(json.dumps({"pid": os.getpid(), "sessionId": "alive-one"}))
    (tmp_path / "2.json").write_text(json.dumps({"pid": dead_pid(), "sessionId": "left-over"}))
    assert live.ids(str(tmp_path)) == {"alive-one"}


def test_broken_or_foreign_files_are_skipped(tmp_path):
    (tmp_path / "half.json").write_text('{"pid": 1')  # a claude writing it right now
    (tmp_path / "list.json").write_text("[1, 2]")
    (tmp_path / "noid.json").write_text(json.dumps({"pid": os.getpid()}))
    (tmp_path / "x.key").write_text("not json at all")
    assert live.ids(str(tmp_path)) == set()


def test_a_missing_folder_is_no_sessions(tmp_path):
    assert live.ids(str(tmp_path / "none")) == set()
