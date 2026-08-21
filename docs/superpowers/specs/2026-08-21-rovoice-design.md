# rovoice — Romanian push-to-talk for Claude Code

**Date:** 2026-08-21
**Status:** Design approved, pending implementation
**Location:** `~/Projects/Infrastructure/speech-to-text-ro-en/`

## Problem

Claude Code's built-in dictation cannot handle Romanian. Verified in the CLI
binary (v2.1.238): the supported dictation set is hardcoded to twenty ISO
codes.

```
en es fr ja de pt it ko hi id ru pl tr nl uk el cs da sv no
```

`ro` is absent — the string `romanian` does not appear anywhere in the binary.
Setting it anyway hits an explicit fallback path:

> `" is not a supported dictation language; using English. Change it via /config."`

Romanian speech is therefore force-decoded as English, producing garbage.

A second, independent blocker: the setting is labelled *"preferred **response**
and voice language"* — one control for both input and output. Even if Romanian
were added, selecting it would make Claude reply in Romanian. The requirement
is speak-Romanian / receive-English, which the built-in cannot express.

## Goal

A small desktop app. Pick a Claude Code session from a list, hold Space, speak
Romanian, release. English text appears in that session's prompt, unsent.

The full loop:

1. Focus the rovoice app and select the target session
2. Hold **Space**, speak Romanian, release
3. Text is transcribed, translated, and pasted into the target window
4. Pasting activates that window, so focus lands in Claude Code
5. The user reads the English and presses Enter

## Non-goals

- **Global hotkeys.** No key is grabbed system-wide. Space is captured only
  while the app window has focus. See "Why Space only inside the app".
- Replacing Claude Code's built-in English dictation. Space still works there
  as before; nothing is taken away from it.
- Auto-sending. Text is pasted; the user presses Enter. This is a hard
  requirement, not a default.
- Wayland support. The machine runs X11 and this design depends on it.
- Translating Claude's responses back to Romanian.

---

## Measured findings

All numbers below come from a spike on the target machine (RTX 5070 Ti,
compute capability 12.0), not from estimates.

| Question | Result |
|---|---|
| CTranslate2 on Blackwell sm_120 | Works |
| Whisper `large-v3` cold load | 1.3s, once |
| VRAM, model resident | 5.1 GB of 16 GB |
| Romanian transcription, 11.5s clip | 0.47s |
| Transcription accuracy | Near-perfect, diacritics intact |
| Whisper one-pass `task=translate` | **Rejected — see below** |
| Whisper `initial_prompt` glossary | No measurable effect |
| `claude -p --model haiku` | Correct output, 19.9s — too slow |
| Direct OAuth call to Haiku 4.5 | Correct output, 1.08s |

### Why one-pass translation was rejected

Whisper can emit English directly via `task=translate`, which would have meant
one model and roughly 0.45s end to end. Tested against real dictation:

> **Spoken:** Fă un pull request pe branch-ul de dev, rulează testele și dacă
> trece build-ul, dă merge în main. Verifică și dacă stamp-ul nu mai are gas pe
> wallet.

> **One-pass output:** Make a pull request on the dev branch, run the tests and
> if the build passes, **go to main**. Verify if **this emporum** still has gas
> on the wallet.

Two failures. `dă merge în main` became "go to main" — Whisper read the English
git verb *merge* as the Romanian verb *a merge* (to go). "Go to main" and
"merge into main" are different instructions, and nothing downstream could
detect the substitution. Separately, `stamp-ul` became "this emporum", a
hallucination.

Supplying a domain glossary through `initial_prompt` changed neither error.

The same audio transcribed to Romanian was almost flawless — `pull request`,
`branch-ul de dev`, `build-ul`, `dă merge în main`, `gas pe wallet` all
correct. The weakness is isolated to Whisper's translation head, not its
Romanian recognition.

**Conclusion:** transcribe with Whisper, translate with an LLM. Two stages are
mandatory, not an optimisation.

### Why the LLM stage calls the API directly

Three routes were measured:

| Route | Latency | Verdict |
|---|---|---|
| `claude -p --model haiku` | 19.9s | Rejected — CLI startup dominates |
| Existing `claude-code-proxy` | not measured | Rejected — model allowlist predates Haiku 4.5; extra process and hop |
| Direct OAuth → `api.anthropic.com` | 1.08s | **Selected** |

The subscription token at `~/.claude/.credentials.json` → `claudeAiOauth`
carries scope `user:inference` on a `max` / `default_claude_max_20x` tier.
A direct call with `authorization: Bearer <accessToken>` and
`anthropic-beta: oauth-2025-04-20` returns a correct translation in 1.08s at
167 in / 42 out tokens.

The `claude-code-proxy` README claims a Claude Code identity sentence is
required in the system prompt. The test call succeeded without it; the claim is
stale.

**Accepted risk:** this is not an officially supported use of a subscription
token. It works today and could stop working. The mitigation is a one-line
header swap to an API key, so `translate.py` must keep credential selection
behind a single function.

---

## Architecture

```
app window ──► recorder ──► stt ──────────► translate ─────────► inject
Space held     arecord      whisper          Haiku 4.5            xclip +
               16k mono     large-v3         via OAuth            wmctrl
                            local GPU        HTTPS
   │             0.45s        1.08s            0.05s
   │
   └── Space released                    total ≈ 1.5s
```

### Modules

| Module | Responsibility | Depends on |
|---|---|---|
| `app.py` | GTK window, session list, Space key handling, level meter | PyGObject / GTK3 |
| `recorder.py` | Record while held, return WAV path | `arecord` |
| `stt.py` | Romanian audio → Romanian text | faster-whisper |
| `translate.py` | Romanian text → English text | stdlib `urllib` |
| `router.py` | Enumerate and remember target windows | `wmctrl` |
| `inject.py` | Place text in the target window | `xclip`, `wmctrl`, `xdotool` |
| `pipeline.py` | Own the model, wire recorder → stt → translate → inject | all of the above |

Each module is independently testable: `stt.py` takes a WAV path and returns a
string; `translate.py` takes a string and returns a string; `inject.py` takes a
string and a window id; `router.py` parses `wmctrl` output. Only `app.py`
touches GTK, and it contains no pipeline logic — so the whole pipeline is
testable headlessly.

### The app

```
┌─ rovoice ──────────────────────── ● ─┐
│ Target session                       │
│  ● Romanian voice to Cloud Code…     │
│  ○ Ubuntu ISO download               │
│  ○ pons launchpad audit          ⟳   │
│                                      │
│  ▓▓▓▓▓▒░░  listening…  0:03          │
│                                      │
│  last: "merge into main and check…"  │
└──────────────────────────────────────┘
```

GTK3 via PyGObject, with an `AyatanaAppIndicator3` tray icon. Both are already
present on the machine; no new system packages.

The session list refreshes from window titles on a timer and on window-focus
changes. The level meter exists because the first recorded sample peaked at
12% of full scale — quiet enough that silent-mic failures are plausible, and
the user should see input registering before releasing the key. The last
translation is displayed so a bad one is visible without switching windows.

### Key choices and their reasons

**Why Space only inside the app.** Push-to-talk needs both key edges. Catching
a key globally requires `XGrabKey`, which consumes it system-wide — grabbing
Space would make it impossible to type a space in any application. Passive
listening avoids the grab but hits key-repeat: holding Space for three seconds
emits roughly thirty spaces into whatever has focus, which would then need
deleting. Long-press detection inverts the problem, delaying every short press
by the hold threshold and making normal typing lag.

Inside a focused GTK window none of this applies. Space is an ordinary
key-press/key-release event on a widget, no grab involved, no effect on any
other application. Claude Code's built-in dictation keeps working exactly as it
does today.

The cost is that recording starts only when the app has focus. That is
acceptable because the paste step activates the target window anyway — so the
natural rhythm is: focus app, hold Space, speak, release, focus lands in Claude
Code with the text ready for review.

**Model resident in the app process.** Loading costs 1.3s. Paying it per
utterance would double perceived latency; parking 5 GB of VRAM is the cheaper
trade. The model loads in a background thread at startup so the window appears
immediately, with recording disabled until it is ready.

**GTK work happens on the main thread.** Recording, inference, and the HTTPS
call all run on a worker thread; UI updates are marshalled back with
`GLib.idle_add`. Blocking the GTK main loop during a 1.5s pipeline would freeze
the level meter and make the app look hung.

**Token read fresh from disk per call.** Claude Code refreshes the OAuth token
in place, so re-reading picks that up for free. On HTTP 401, re-read once and
retry; if it still fails, notify rather than silently dropping the utterance.

**Paste, never auto-send.** A mistranslated trading instruction that
auto-executes is unacceptable. The user reviews and presses Enter.

**Both languages logged.** `~/.local/share/rovoice/history.jsonl` records
Romanian and English per utterance. The prompt stays clean English; the
original is recoverable when a translation looks wrong. Costs no tokens.

### Window targeting

PID-based targeting is impossible: every terminal window belongs to one
`gnome-terminal-server` process. Verified — two distinct Claude sessions both
reported PID 10895.

Claude Code writes the session topic into the window title, which gives a
human-readable handle:

```
0x0440000a  ◑ Romanian voice to Cloud Code translation bot
0x0445ffcb  ✳ Ubuntu ISO download
```

The leading glyph is a status indicator and changes as the session works, so
matching uses the text after it, never the glyph.

The app lists candidate windows and the user clicks one. The chosen window id
is persisted to `~/.local/state/rovoice/target.json` alongside its title at
selection time, so the selection survives a restart. Injection resolves by id;
if that id is gone, it falls back to matching the stored title; if that fails,
the app marks the target missing and disables recording until one is picked.

Candidates are identified by running `claude` processes cross-referenced with
window titles, falling back to offering every window when detection is
uncertain — better to show one window too many than to hide the one the user
wants.

**Known limitation:** several Claude sessions running as tabs inside one window
cannot be distinguished — a window exposes only the active tab's title. Separate
windows work correctly. Documented rather than solved.

### Injection

VTE-based terminals ignore synthetic key events delivered to unfocused windows,
so typing blind into a background window is unreliable. The sequence is:

1. `xclip -selection clipboard` — load the text
2. `wmctrl -ia <id>` — activate the target window
3. `xdotool key --clearmodifiers ctrl+shift+v` — paste

Activating first means the paste travels through XTEST as a real event. This
steals focus, which is acceptable: the user is about to look at that window.

Clipboard paste is preferred over `xdotool type` because it is atomic, handles
diacritics reliably, and does not degrade with message length.

**Unverified.** This is the one component the spike did not exercise, and it is
the first thing to build and test.

### Translation prompt

The system prompt must establish that the speaker is a developer dictating to a
coding agent, that the domain is crypto trading bots and web applications, and
that English technical terms embedded in Romanian stay technical — with
`dă merge în main` → `merge into main` given as an explicit example, since that
is the exact failure being corrected.

Model: `claude-haiku-4-5-20251001`. `max_tokens: 512`.

---

## Error handling

| Failure | Behaviour |
|---|---|
| No speech detected | `notify-send`, discard, no paste |
| Whisper raises | Notify with the error; keep the WAV for diagnosis |
| HTTP 401 | Re-read token, retry once, then notify |
| Network down or API error | Paste the **Romanian** with a `[RO]` marker — degraded but not lost |
| Target window gone | Mark target missing, disable recording, prompt to pick |
| Model still loading | Recording disabled with a visible "loading model…" state |

The offline fallback matters: Claude reads Romanian, so a failed translation
should still deliver the utterance rather than discard it.

## Testing

- `stt.py` — the two recorded samples, asserting known-good Romanian output
- `translate.py` — the `dă merge în main` → `merge into main` case as a
  regression test, since that is the specific defect this design exists to fix
- `router.py` — title parsing against captured `wmctrl -l` output, including
  the status-glyph prefixes and windows with no glyph
- `inject.py` — manual, against a real terminal window
- End to end — hold Space in the app, speak, confirm text lands in the chosen
  window and that nothing is auto-sent

## Installation notes

CTranslate2 needs CUDA libraries that are not installed system-wide. Without
them it fails at **inference**, not at load, which reads as a Blackwell
incompatibility:

```
RuntimeError: Library libcublas.so.12 is not found or cannot be loaded
```

Fix: `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` in the venv, with both
library directories on `LD_LIBRARY_PATH` before the app imports
faster-whisper.

System packages already present and verified: `xdotool`, `wmctrl`, `xclip`,
`arecord`, `notify-send`, `uv`, PyGObject with GTK3 **and** GTK4, and
`AyatanaAppIndicator3` with the `ubuntu-appindicators` GNOME extension enabled.
`sox` is absent; `arecord` is used instead.

The venv must be created with `--system-site-packages` so PyGObject, which is
installed system-wide and not reliably pip-installable, remains importable
alongside faster-whisper.

## Open items

- Recovering domain nouns Whisper mishears (`sniper` → `stamp`). Whisper's
  `initial_prompt` was tested and does not help. Candidate: a correction pass
  in the translation prompt seeded with project names from memory. Deferred
  until real usage shows how often it matters.
- Whether the app should return focus to itself after pasting, enabling
  back-to-back dictation without a click. Deferred — it fights the review step,
  which is the point of not auto-sending.
