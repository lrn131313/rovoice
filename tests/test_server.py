import http.client
import json
import os
import shlex
import subprocess
import sys
import threading
import uuid

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import server  # noqa: E402
from test_history import transcript  # noqa: E402


def sid():
    return str(uuid.uuid4())


class Recorder:
    """Stands in for open_in_terminal: notes (cwd, session_id), opens nothing."""

    def __init__(self):
        self.calls = []

    def __call__(self, cwd, session_id):
        self.calls.append((cwd, session_id))


@pytest.fixture
def world(tmp_path):
    root, sessions = tmp_path / "projects", tmp_path / "sessions"
    work = tmp_path / "work dir"  # a space, as in "COINBASE FUNDING"
    sessions.mkdir()
    work.mkdir()
    return root, sessions, work


def write_live(sessions, session_id, pid):
    (sessions / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": session_id}))


class TestCommandFile:
    def test_resume_runs_claude_in_the_quoted_folder(self):
        s = sid()
        text = server.command_file("/Users/lrn/Proiecte/COINBASE FUNDING", s)
        lines = text.splitlines()
        assert lines[0] == "#!/bin/zsh -i"
        assert 'rm -f -- "$0"' in lines
        assert f"cd -- {shlex.quote('/Users/lrn/Proiecte/COINBASE FUNDING')} || exit 1" in lines
        assert f"claude --resume {s}" in lines
        assert lines[-1] == "exec zsh -i"

    def test_new_runs_plain_claude(self):
        assert "\nclaude\n" in server.command_file("/tmp", None)

    def test_a_folder_name_cannot_break_out_of_the_quotes(self):
        evil = "/tmp/x'; touch /tmp/pwned; echo '"
        text = server.command_file(evil, None)
        assert f"cd -- {shlex.quote(evil)} || exit 1" in text.splitlines()

    @pytest.mark.parametrize("bad", ["abc", "x; rm -rf ~", sid().upper(), sid() + "\n"])
    def test_only_a_uuid_is_accepted_as_session_id(self, bad):
        with pytest.raises(ValueError):
            server.command_file("/tmp", bad)

    def test_open_in_terminal_writes_a_private_file_and_hands_it_to_terminal(self, tmp_path):
        seen = []
        path = server.open_in_terminal("/tmp", None, run=lambda argv, **kw: seen.append(argv), tmp_dir=str(tmp_path))
        assert seen == [["open", "-a", "Terminal", path]]
        assert os.stat(path).st_mode & 0o777 == 0o700
        assert path.endswith(".command") and os.path.dirname(path) == str(tmp_path)

    def test_a_failed_open_leaves_no_file_behind(self, tmp_path):
        def fail(argv, **kw):
            raise subprocess.CalledProcessError(1, argv)
        with pytest.raises(subprocess.CalledProcessError):
            server.open_in_terminal("/tmp", None, run=fail, tmp_dir=str(tmp_path))
        assert os.listdir(tmp_path) == []


class TestChooseFolder:
    def test_a_cancelled_dialog_is_none(self):
        done = subprocess.CompletedProcess([], 1, "", "execution error: User canceled. (-128)\n")
        assert server.choose_folder(run=lambda *a, **k: done) is None

    def test_any_other_failure_is_raised(self):
        done = subprocess.CompletedProcess([], 1, "", "execution error: Not authorized (-1743)\n")
        with pytest.raises(subprocess.CalledProcessError):
            server.choose_folder(run=lambda *a, **k: done)

    def test_the_path_comes_back_without_its_trailing_slash(self):
        done = subprocess.CompletedProcess([], 0, "/Users/lrn/Proiecte/\n", "")
        assert server.choose_folder(run=lambda *a, **k: done) == "/Users/lrn/Proiecte"


class TestApi:
    def test_resume_opens_the_conversation_in_its_own_folder(self, world):
        root, sessions, work = world
        s = sid()
        transcript(str(root), "-work", s, str(work), title="T")
        rec = Recorder()
        api = server.Api(str(root), str(sessions), opener=rec)
        assert api.resume(s) == (200, {"ok": True})
        assert rec.calls == [(str(work), s)]

    def test_an_unknown_id_is_refused(self, world):
        root, sessions, _ = world
        rec = Recorder()
        status, _ = server.Api(str(root), str(sessions), opener=rec).resume(sid())
        assert status == 404 and rec.calls == []

    def test_a_malformed_id_is_refused(self, world):
        root, sessions, _ = world
        rec = Recorder()
        for bad in ("../../etc", None, 7):
            assert server.Api(str(root), str(sessions), opener=rec).resume(bad)[0] == 400
        assert rec.calls == []

    def test_a_running_conversation_is_not_opened_twice(self, world):
        root, sessions, work = world
        s = sid()
        transcript(str(root), "-work", s, str(work), title="T")
        write_live(sessions, s, os.getpid())
        rec = Recorder()
        status, _ = server.Api(str(root), str(sessions), opener=rec).resume(s)
        assert status == 409 and rec.calls == []

    def test_new_needs_an_existing_absolute_folder(self, world):
        root, sessions, work = world
        rec = Recorder()
        api = server.Api(str(root), str(sessions), opener=rec)
        assert api.new(str(work / "missing"))[0] == 400
        assert api.new("relative/path")[0] == 400
        assert api.new(str(work)) == (200, {"ok": True})
        assert rec.calls == [(os.path.realpath(work), None)]

    def test_listing_marks_live_and_shortens_home(self, world, monkeypatch):
        root, sessions, work = world
        monkeypatch.setenv("HOME", str(work.parent))
        a, b = sid(), sid()
        transcript(str(root), "-work", a, str(work), title="running", age_s=10)
        transcript(str(root), "-work", b, str(work), title="idle", age_s=20)
        write_live(sessions, a, os.getpid())
        rows = server.Api(str(root), str(sessions)).listing()["conversations"]
        assert [(r["title"], r["live"]) for r in rows] == [("running", True), ("idle", False)]
        assert rows[0]["folder"] == "~/work dir"


@pytest.fixture
def running(world):
    root, sessions, work = world
    s = sid()
    transcript(str(root), "-work", s, str(work), title="T")
    rec = Recorder()
    srv = server.make_server(server.Api(str(root), str(sessions), opener=rec, chooser=lambda: None), "tok")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, s, rec
    srv.shutdown()
    srv.server_close()


def call(srv, method, path, token="tok", host=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=10)
    headers = {"Host": host or srv.expected_host}
    if token is not None:
        headers["X-Token"] = token
    data = None if body is None else json.dumps(body)
    if data is not None:
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=data, headers=headers)
    res = conn.getresponse()
    out = res.status, res.read()
    conn.close()
    return out


class TestHttp:
    def test_the_url_carries_the_token_only_in_the_fragment(self, running):
        srv, _, _ = running
        assert srv.url == f"http://{srv.expected_host}/#tok"

    def test_the_api_needs_the_token(self, running):
        srv, _, _ = running
        assert call(srv, "GET", "/api/conversations", token=None)[0] == 403
        assert call(srv, "GET", "/api/conversations", token="wrong")[0] == 403
        status, body = call(srv, "GET", "/api/conversations")
        assert status == 200 and len(json.loads(body)["conversations"]) == 1

    def test_another_host_name_is_refused(self, running):
        srv, _, _ = running
        assert call(srv, "GET", "/", host=f"evil.example:{srv.server_port}")[0] == 403
        assert call(srv, "GET", "/api/conversations", host=f"localhost:{srv.server_port}")[0] == 403

    def test_resume_over_http_reaches_the_opener(self, running):
        srv, s, rec = running
        assert call(srv, "POST", "/api/resume", body={"id": s})[0] == 200
        assert [x[1] for x in rec.calls] == [s]
        assert call(srv, "POST", "/api/resume", token=None, body={"id": s})[0] == 403
        assert len(rec.calls) == 1

    def test_a_cancelled_folder_choice_is_null(self, running):
        srv, _, _ = running
        status, body = call(srv, "POST", "/api/choose-folder", body={})
        assert status == 200 and json.loads(body) == {"path": None}

    def test_the_page_and_its_files_are_served_and_nothing_else(self, running):
        srv, _, _ = running
        assert call(srv, "GET", "/", token=None)[0] == 200
        for name in ("app.js", "app.css"):
            assert call(srv, "GET", "/" + name, token=None)[0] == 200
        for bad in ("/../server.py", "/%2e%2e/server.py", "/../../tests/test_server.py", "/missing.js"):
            assert call(srv, "GET", bad, token=None)[0] == 404
