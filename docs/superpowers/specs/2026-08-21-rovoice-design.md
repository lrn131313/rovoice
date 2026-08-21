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

Hold a key, speak Romanian, release. English text appears in a chosen Claude
Code window, ready to send.

## Non-goals

- Replacing Claude Code's built-in English dictation. Both coexist on
  different keys.
- Auto-sending. Text is pasted; the user presses Enter.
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
hold F9 ──► recorder ──► stt ──────────► translate ─────────► inject
            arecord      whisper          Haiku 4.5            xclip +
            16k mono     large-v3         via OAuth            wmctrl
                         local GPU        HTTPS
              │            0.45s            1.08s               0.05s
              │
              └── release F9                    total ≈ 1.5s
```

### Modules

| Module | Responsibility | Depends on |
|---|---|---|
| `hotkey.py` | Grab a key globally, emit press and release | python-xlib |
| `recorder.py` | Record while held, return WAV path | `arecord` |
| `stt.py` | Romanian audio → Romanian text | faster-whisper |
| `translate.py` | Romanian text → English text | stdlib `urllib` |
| `router.py` | Choose and remember the target window | `wmctrl`, `zenity` |
| `inject.py` | Place text in the target window | `xclip`, `wmctrl`, `xdotool` |
| `daemon.py` | Own the model, wire the pipeline | all of the above |

Each module is independently testable: `stt.py` takes a WAV path and returns a
string; `translate.py` takes a string and returns a string; `inject.py` takes a
string and a window id. No module imports the daemon.

### Key choices and their reasons

**X11 `XGrabKey`, not a GNOME shortcut.** GNOME custom shortcuts fire on press
only and cannot report release. Push-to-talk needs both edges. `XGrabKey`
also avoids root and the `input` group, which an evdev approach would require.

**Model resident in a daemon.** Loading costs 1.3s. Paying it per keystroke
would triple perceived latency; parking 5 GB of VRAM is the cheaper trade.

**Default key F9.** Space is taken by Claude Code's own dictation, and both
should keep working — Space for English, F9 for Romanian. Configurable.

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

`rovoice target` lists candidate windows in a zenity dialog. The chosen window
id is stored in `~/.local/state/rovoice/target.json` alongside its title at
selection time. Injection resolves by id; if that id is gone, it falls back to
matching the stored title, and if that fails, reopens the picker.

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
| Target window gone | Reopen the picker |
| Daemon not running | Hotkey is simply not grabbed; nothing happens |

The offline fallback matters: Claude reads Romanian, so a failed translation
should still deliver the utterance rather than discard it.

## Testing

- `stt.py` — the two recorded samples, asserting known-good Romanian output
- `translate.py` — the `dă merge în main` → `merge into main` case as a
  regression test, since that is the specific defect this design exists to fix
- `router.py` — title parsing against captured `wmctrl -l` output, including
  the status-glyph prefixes
- `inject.py` — manual, against a real terminal window
- End to end — hold key, speak, confirm text lands in the chosen window

## Installation notes

CTranslate2 needs CUDA libraries that are not installed system-wide. Without
them it fails at **inference**, not at load, which reads as a Blackwell
incompatibility:

```
RuntimeError: Library libcublas.so.12 is not found or cannot be loaded
```

Fix: `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` in the venv, with both
library directories on `LD_LIBRARY_PATH` at daemon start.

System packages already present: `xdotool`, `wmctrl`, `xclip`, `zenity`,
`arecord`, `notify-send`, `uv`, `ollama`. `sox` is absent; `arecord` is used
instead.

## Open items

- Hotkey confirmation — F9 assumed, not chosen by the user
- Recovering domain nouns Whisper mishears (`sniper` → `stamp`). Whisper's
  `initial_prompt` was tested and does not help. Candidate: a correction pass
  in the translation prompt seeded with project names from memory. Deferred
  until real usage shows how often it matters.
