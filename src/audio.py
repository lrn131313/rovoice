"""Which microphone to record from.

The app used to take whatever ALSA calls "default", which follows the system's
chosen input. That is invisible from inside the app, and when the chosen input
goes quiet — a headset with its own mute switch, verified silent here even when
read straight from ALSA with its capture switch on and its volume at 0dB —
holding Space produces nothing with no way to tell why from the window.

So the device is named, listed, and can be probed for signal before the user
trusts it with a sentence.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass

DEFAULT_ID = "default"
DEFAULT_LABEL = "System default"

# card 1: III [HyperX Cloud III], device 0: USB Audio [USB Audio]
_CARD_RE = re.compile(
    r"^card (?P<index>\d+): (?P<id>\S+) \[(?P<name>[^\]]+)\], "
    r"device (?P<device>\d+): (?P<kind>.*?) \[(?P<detail>[^\]]+)\]"
)

SAMPLE_RATE = 16000
PROBE_SECONDS = 0.7
SIGNAL_FLOOR = 0.004  # below this a recording carries no speech, only noise


@dataclass(frozen=True)
class Device:
    id: str      # what to hand arecord -D
    label: str   # what to show a person

    @property
    def is_default(self) -> bool:
        return self.id == DEFAULT_ID


def parse_cards(listing: str) -> list[Device]:
    """Capture devices from `arecord -l` output.

    plughw rather than hw: it lets ALSA convert the rate and format, so a
    device that only records at 48kHz still yields the 16kHz Whisper wants.
    """
    found: list[Device] = []
    seen: set[str] = set()
    for line in listing.splitlines():
        match = _CARD_RE.match(line.strip())
        if not match:
            continue
        device_id = f"plughw:CARD={match['id']},DEV={match['device']}"
        if device_id in seen:
            continue
        seen.add(device_id)
        name, detail = match["name"], match["detail"]
        # "HyperX Cloud III" alone reads better than repeating "USB Audio";
        # the detail only earns its place when it says something new.
        label = name if detail.lower() in name.lower() else f"{name} — {detail}"
        found.append(Device(id=device_id, label=label))
    return found


def devices() -> list[Device]:
    """Every input the app can record from, system default first."""
    try:
        listing = subprocess.run(["arecord", "-l"], capture_output=True,
                                 text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        listing = ""
    return [Device(DEFAULT_ID, DEFAULT_LABEL)] + parse_cards(listing)


def label_for(device_id: str | None) -> str:
    """A name for whatever is currently selected, for messages and buttons."""
    if not device_id or device_id == DEFAULT_ID:
        return DEFAULT_LABEL
    for device in devices():
        if device.id == device_id:
            return device.label
    return device_id


SIGNAL = "signal"
SILENT = "silent"
IN_USE = "in use"


@dataclass(frozen=True)
class Reading:
    """What a short listen found. `peak` is meaningless unless `opened`."""
    opened: bool
    peak: float = 0.0

    @property
    def state(self) -> str:
        if not self.opened:
            return IN_USE
        return SIGNAL if self.peak >= SIGNAL_FLOOR else SILENT

    @property
    def usable(self) -> bool:
        """In use is not a verdict against the device — only silence is.

        PipeWire holds the card whenever it is the system input, so reading
        that card straight from ALSA gets nothing. Reporting that as "silent"
        told the user their working headset was dead.
        """
        return self.state != SILENT


def probe(device_id: str | None, seconds: float = PROBE_SECONDS) -> Reading:
    """Listen briefly and report what came back.

    A device that cannot be opened is reported as in use rather than silent.
    The two look identical from the sample data — both yield nothing — but
    they mean opposite things, and calling a busy device silent is what makes
    the list untrustworthy.
    """
    import numpy as np

    command = ["arecord", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE),
               "-c", "1", "-t", "raw", "-d", str(max(1, round(seconds)))]
    if device_id and device_id != DEFAULT_ID:
        command += ["-D", device_id]
    try:
        done = subprocess.run(command, capture_output=True,
                              timeout=seconds + 5)
    except (OSError, subprocess.SubprocessError):
        return Reading(opened=False)
    if done.returncode != 0 or not done.stdout:
        return Reading(opened=False)
    samples = np.frombuffer(done.stdout, dtype=np.int16)
    if samples.size == 0:
        return Reading(opened=False)
    return Reading(opened=True, peak=float(np.abs(samples).max()) / 32768.0)


def has_signal(peak: float) -> bool:
    return peak >= SIGNAL_FLOOR
