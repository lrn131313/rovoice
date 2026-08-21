# rovoice

Hold Space, speak Romanian, get English in a Claude Code prompt.

Claude Code's built-in dictation supports twenty languages and Romanian is not
one of them, so Romanian speech is force-decoded as English and comes out as
noise. Its single Language setting also controls the reply language, so even if
Romanian were added, choosing it would make Claude answer in Romanian.

## Use

Launch from the desktop shortcut, or run `bin/rovoice`.

1. Click the app window, pick a session from the list
2. Hold **Space**, speak Romanian, release
3. English lands in that session's prompt, **unsent**
4. Press **Enter** there to send

Sessions are grouped by the terminal window holding them. That grouping is
learned as tabs become visible; **Find tabs** completes it immediately by
cycling through each terminal's tabs and returning to where it started.

Space is captured only while the app window is focused. Nothing is grabbed
system-wide, so Space works normally everywhere else — including Claude Code's
own English dictation.

## How it works

```
hold Space ─► arecord ─► whisper large-v3 ─► Haiku 4.5 ─► xclip + tab switch
              16k mono   local, GPU          OAuth        paste into prompt
                0.46s        1.12s                            ~1.5s total
```

Transcription and translation are separate stages because Whisper's own
translation is wrong in the way that matters here. On real dictation it
rendered `dă merge în main` as **"go to main"** — reading the English git verb
*merge* as the Romanian verb *a merge* (to go). That is a different
instruction, and nothing downstream could detect the substitution. Whisper's
Romanian *transcription* is near-perfect; only its translation head is weak.

The translation call uses the Claude Code subscription token from
`~/.claude/.credentials.json`, re-read per call so refreshes are picked up.
This is not an officially supported use of that token. If it stops working,
swap the Authorization header in `translate.py` for an API key — nothing else
changes.

## Requirements

Already present on this machine; listed for a rebuild.

- X11 (not Wayland), GNOME Terminal
- `xdotool`, `wmctrl`, `xclip`, `arecord`, PyGObject with GTK 3
- NVIDIA GPU, ~5 GB free VRAM with the model resident
- A logged-in Claude Code with a valid token

Create the venv with `--system-site-packages` — PyGObject is installed
system-wide and is not reliably pip-installable.

```
uv venv --python 3.12 --system-site-packages .venv
uv pip install faster-whisper nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10" pytest
```

## Configuration

`~/.config/rovoice/config.json`

| Key | Default | Meaning |
|---|---|---|
| `history_days` | `7` | Days to keep transcripts. `0` disables the log entirely. |

Transcripts go to `~/.local/share/rovoice/history.jsonl`, one line per
utterance with both languages, pruned on every write. Roughly 275 bytes each.
The log exists because it turns a silent failure into an immediate answer — a
paste that landed nowhere was diagnosed from it in seconds.

State lives in `~/.local/state/rovoice/`. Window ids change across reboots, so
the grouping resets after a restart until tabs are seen again or **Find tabs**
is pressed.

## Things that cost time, recorded so they are not rediscovered

**Terminal shortcuts are user-configurable.** This machine uses `Ctrl+V` to
paste and `Ctrl+T` for a new tab, not the GNOME defaults. Hardcoded default
shortcuts do nothing at all, silently, and look exactly like "GNOME Terminal
ignores synthetic keys". Bindings are read from gsettings at runtime.

**Claude Code prefixes terminal titles with a status glyph** that changes as
the session works. Comparing raw titles means the correct tab is cycled past
unrecognised and nothing is ever pasted. Normalise before comparing.

**A tab's title is the session name when the user set one, and the aiTitle
only when the name was auto-derived** (`nameSource: "derived"`). Always
preferring aiTitle makes the app's list impossible to match against the tab
bar.

**VTE ignores synthetic events sent to unfocused windows**, so `xdotool
--window` does nothing. The target must genuinely hold focus, which makes
verifying focus a safety requirement — an unverified keystroke goes to
whichever window is in front.

**`LD_LIBRARY_PATH` set from inside Python is ignored**; glibc resolves it at
process start. The CUDA libraries are `dlopen`'d with `RTLD_GLOBAL` instead,
which also removes any need for a launcher wrapper. Without them CTranslate2
fails at *inference*, not at load, which reads as a GPU incompatibility.

**`pgrep -f` matches the shell running it** when the pattern appears in its own
command line. Match on the resolved executable instead.

## Tests

```
.venv/bin/python -m pytest tests/ -q
```

Tests needing a valid Claude token skip themselves. The suite pins both bugs
that produced silent failures: the status-glyph title mismatch, and preferring
aiTitle over a user-set session name.
