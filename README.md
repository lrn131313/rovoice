# Conversații (formerly RoVoice)

Find a past Claude Code conversation and open it again — or start a new one in a folder — with a click.
A small macOS app: **Conversații** in Launchpad/Spotlight.

Until 2026-10-14 this was RoVoice (hold Space, speak Romanian, get English in a Claude Code prompt) on
the Linux PC. On the move to the Mac the speech part was removed at the owner's request; only the
conversation picker stayed, because it is the quickest way to find a session. The speech code is in
the git history (last version: the commit before "Conversation picker only").

## Use

- **Recente**: every conversation, grouped by folder, newest folder first; the first six of each,
  **Arată toate** for the rest; **Nouă aici** starts a new conversation in that folder.
- **Dosare**: the folders that have conversations, alphabetically; click one to see its
  conversations; **Conversație nouă aici**.
- **Conversație nouă în alt dosar…**: the macOS folder chooser, then a new conversation there.
- The search box filters both views by title and by folder.
- A click opens Terminal in a new window, in the conversation's folder, running
  `claude --resume <id>` (or `claude` for a new one) through `zsh -i`, so `~/.zshrc` and its
  `claude` alias apply. After Claude exits the window stays at a prompt in that folder.
- A conversation that is running right now is shown as **rulează** and cannot be opened a second
  time: two processes would write the same transcript.

## How it works

```
Conversații.app (macos/WebShell: WKWebView) ──pipe──► src/server.py (127.0.0.1, random port)
                                                        ├─ history.py: ~/.claude/projects/*/*.jsonl (tail only)
                                                        ├─ live.py:    ~/.claude/sessions/<pid>.json, pid alive
                                                        └─ open -a Terminal <private one-shot .command file>
```

- The server prints its URL (token in the fragment) on stdout; the window reads it through a pipe,
  so the token is never on a command line. Every API call carries it in `X-Token`, and the `Host`
  header must be the server's own `127.0.0.1:<port>`.
- A conversation is opened only by its id, which must be a UUID listed by the last scan; its folder
  comes from the transcript, not from the page. The `.command` file is 0700 in `$TMPDIR` and deletes
  itself when Terminal runs it.
- Titles: the transcript's `aiTitle`, else the last prompt, else "Untitled conversation".
  Conversations whose folder no longer exists are not listed (`claude --resume` must run there).
- Page errors and server errors go to `~/.local/state/conversatii/app.log`.

## Build (macOS)

```
macos/build-app.sh          # swiftc + ~/bin/mac-app-bundle -> ~/Applications/Conversații.app
```

Needs Homebrew's `python3.12` (stdlib only) and the Xcode command line tools (`swiftc`).

## Tests

```
uv venv --python /opt/homebrew/bin/python3.12 .venv
uv pip install --python .venv/bin/python --require-hashes -r requirements-dev.txt
.venv/bin/python -m pytest tests/ -q
```

## Things that cost time, recorded so they are not rediscovered

**The encoded project folder name is not a way back to the folder** (`/a/b-c` and `/a/b/c` encode
the same); the real path is read from a `cwd` field inside the transcript (history.py).

**Homebrew's Python on macOS 27 hangs in `socket.getfqdn("127.0.0.1")`**, which
`http.server.HTTPServer.server_bind` calls; the server binds without it.
