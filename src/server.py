"""Conversații: the local server behind the macOS window (macos/WebShell). Lists every Claude Code
conversation (history.py) and opens one, or a new one in a folder, in Terminal.

Guarded like Domain Radar's server: the token travels only inside the URL printed on stdout (a pipe to
the window, never a command line), every API call carries it in X-Token, and the Host header must be
this server's own 127.0.0.1:<port> (a page on another site cannot reach the API through DNS tricks).

Opening in Terminal: a one-shot .command file in this user's private $TMPDIR, opened with
`open -a Terminal`. Terminal runs it in a new window under zsh -i (so ~/.zshrc and its `claude` alias
apply, as in a window opened by hand); the file deletes itself first. The folder and the session id are
the only values in it: the folder is shell-quoted, the id must be a UUID that the last scan listed.
"""
from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import re
import secrets
import shlex
import socketserver
import subprocess
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import history
import live

WEB_DIR = Path(__file__).resolve().parent / "web"
SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
MAX_BODY = 64 * 1024
log = logging.getLogger("conversatii.server")


def command_file(cwd: str, session_id: str | None) -> str:
    """The text of the .command file that opens one conversation in `cwd`."""
    if session_id is not None and not SESSION_ID.fullmatch(session_id):
        raise ValueError(f"not a session id: {session_id!r}")
    run = "claude" if session_id is None else f"claude --resume {session_id}"
    return (
        "#!/bin/zsh -i\n"
        "# Written by Conversații: one Claude Code conversation in its folder. It deletes itself first.\n"
        'rm -f -- "$0"\n'
        f"cd -- {shlex.quote(cwd)} || exit 1\n"
        f"{run}\n"
        # the window stays usable in that folder after Claude exits, like a tab opened by hand
        "exec zsh -i\n"
    )


def open_in_terminal(cwd: str, session_id: str | None, run=subprocess.run, tmp_dir: str | None = None) -> str:
    """Writes the .command file (0700, private temp folder) and hands it to Terminal. Returns its path."""
    fd, path = tempfile.mkstemp(prefix="conversatie-", suffix=".command", dir=tmp_dir)
    with os.fdopen(fd, "w") as fh:
        fh.write(command_file(cwd, session_id))
    os.chmod(path, 0o700)
    try:
        run(["open", "-a", "Terminal", path], check=True, capture_output=True, timeout=20)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        # Terminal never got it, so nothing will delete it: do it here, then let the caller report it.
        os.unlink(path)
        raise
    return path


def choose_folder(run=subprocess.run) -> str | None:
    """The macOS folder chooser; None when cancelled."""
    proc = run(["osascript", "-e", 'POSIX path of (choose folder with prompt "Dosarul conversației noi")'],
               capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        if "(-128)" in proc.stderr:  # "User canceled (-128)": the dialog was closed
            return None
        raise subprocess.CalledProcessError(proc.returncode, "osascript", stderr=proc.stderr)
    return proc.stdout.strip().rstrip("/") or "/"


class Api:
    """The state behind the endpoints: the last scan, kept so an id can be checked against it."""

    def __init__(self, projects_dir: str | None = None, sessions_dir: str | None = None,
                 opener=open_in_terminal, chooser=choose_folder):
        self.projects_dir = projects_dir
        self.sessions_dir = sessions_dir
        self.opener, self.chooser = opener, chooser
        self.cache: dict = {}
        self.known: dict[str, history.Conversation] = {}
        self.lock = threading.Lock()

    def scan(self) -> list[history.Conversation]:
        live_ids = live.ids() if self.sessions_dir is None else live.ids(self.sessions_dir)
        with self.lock:
            convs = history.conversations(self.projects_dir, live_ids=live_ids, cache=self.cache)
            self.known = {c.session_id: c for c in convs}
        return convs

    def listing(self) -> dict:
        home = os.path.expanduser("~")
        def shown(path):
            return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path
        return {"conversations": [
            {"id": c.session_id, "cwd": c.cwd, "folder": shown(c.cwd), "project": c.project,
             "title": c.title, "modified": c.modified, "live": c.live} for c in self.scan()]}

    def resume(self, session_id: str) -> tuple[int, dict]:
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            return 400, {"error": "Cod de conversație invalid."}
        self.scan()  # fresh: the conversation may have started running since the list was drawn
        conv = self.known.get(session_id)
        if conv is None:
            return 404, {"error": "Conversația nu mai există (sau dosarul ei a dispărut)."}
        if conv.live:
            return 409, {"error": "Conversația rulează deja într-o fereastră: două ar scrie în aceeași istorie."}
        self.opener(conv.cwd, session_id)
        return 200, {"ok": True}

    def new(self, cwd: str) -> tuple[int, dict]:
        if not isinstance(cwd, str) or not os.path.isabs(cwd) or not os.path.isdir(cwd):
            return 400, {"error": "Dosarul nu există."}
        self.opener(os.path.realpath(cwd), None)
        return 200, {"ok": True}


class Handler(BaseHTTPRequestHandler):
    server_version = "Conversatii"

    def log_message(self, fmt, *args):
        log.debug("%s " + fmt, self.address_string(), *args)

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        return self.headers.get("Host") == self.server.expected_host

    def _authorized(self) -> bool:
        token = self.headers.get("X-Token", "")
        return self._host_ok() and hmac.compare_digest(token.encode(), self.server.token.encode())

    def do_GET(self):
        path = urlparse(self.path).path
        if not self._host_ok():
            return self._send(403, b"", "text/plain")
        if path.startswith("/api/"):
            if not self._authorized():
                return self._json(403, {"error": "forbidden"})
            if path == "/api/conversations":
                return self._json(200, self.server.api.listing())
            return self._json(404, {"error": "not found"})
        name = "index.html" if path == "/" else path.lstrip("/")
        file = (WEB_DIR / name).resolve()
        if WEB_DIR not in file.parents or not file.is_file() or file.suffix not in TYPES:
            return self._send(404, b"", "text/plain")
        self._send(200, file.read_bytes(), TYPES[file.suffix])

    def do_POST(self):
        path = urlparse(self.path).path
        if not self._authorized():
            return self._json(403, {"error": "forbidden"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self._json(400, {"error": "bad length"})
        if length > MAX_BODY:
            return self._json(413, {"error": "too large"})
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._json(400, {"error": "bad json"})
        if not isinstance(body, dict):
            return self._json(400, {"error": "bad json"})
        api = self.server.api
        actions = {
            "/api/resume": ("Terminal nu a putut fi deschis", lambda: api.resume(body.get("id"))),
            "/api/new": ("Terminal nu a putut fi deschis", lambda: api.new(body.get("cwd"))),
            "/api/choose-folder": ("Alegerea dosarului nu a mers", lambda: (200, {"path": api.chooser()})),
        }
        if path not in actions:
            return self._json(404, {"error": "not found"})
        failed, action = actions[path]
        try:
            return self._json(*action())
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as e:
            log.exception("%s failed", path)
            detail = (getattr(e, "stderr", None) or str(e)).strip()
            return self._json(500, {"error": f"{failed}: {detail}"})


class _LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind asks DNS for the bind address's name (socket.getfqdn) and nothing here
        # uses it; Homebrew's Python on macOS 27 hangs in that reverse lookup of 127.0.0.1.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_server(api: Api, token: str, port: int = 0) -> ThreadingHTTPServer:
    srv = _LocalServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    srv.api, srv.token = api, token
    srv.expected_host = f"127.0.0.1:{srv.server_port}"
    srv.url = f"http://{srv.expected_host}/#{token}"
    return srv


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="conversatii-server")
    ap.add_argument("--port", type=int, default=0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    srv = make_server(Api(), secrets.token_urlsafe(32), port=args.port)
    print(srv.url, flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
