"""Microphone capture for push-to-talk.

Audio is read from `arecord` as a raw stream rather than letting it write a
WAV directly, so the caller can watch the input level while recording. The
first test recording peaked at 12% of full scale, quiet enough that a dead or
muted microphone is a realistic failure — the level meter exists so the user
notices before releasing the key rather than after.

PortAudio is not installed on this machine and installing it needs root, so
sounddevice is deliberately not used.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import wave

SAMPLE_RATE = 16000  # what Whisper expects; resampling elsewhere is wasted work
CHANNELS = 1
SAMPLE_WIDTH = 2
CHUNK_FRAMES = 1024
MIN_FRAMES = SAMPLE_RATE // 4  # under 0.25s is a mis-press, not speech


class RecorderError(RuntimeError):
    pass


class Recorder:
    """Records while held. `level` tracks input amplitude for the UI."""

    def __init__(self, device: str | None = None) -> None:
        # None means whatever ALSA calls "default", which follows the system
        # setting. An explicit id pins the app to one microphone regardless.
        self.device = device
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._chunks: list[bytes] = []
        self._lock = threading.Lock()
        self.level: float = 0.0  # 0.0 - 1.0, most recent chunk
        self.peak: float = 0.0  # loudest chunk this recording

    @property
    def recording(self) -> bool:
        return self._proc is not None

    def start(self) -> None:
        if self.recording:
            return
        self._chunks = []
        self.level = 0.0
        self.peak = 0.0
        try:
            command = ["arecord", "-q", "-f", "S16_LE", "-r", str(SAMPLE_RATE),
                       "-c", str(CHANNELS), "-t", "raw"]
            if self.device and self.device != "default":
                command += ["-D", self.device]
            self._proc = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            self._proc = None
            raise RecorderError(f"could not start arecord: {exc}") from exc

        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        import numpy as np

        want = CHUNK_FRAMES * SAMPLE_WIDTH * CHANNELS
        while True:
            data = proc.stdout.read(want)
            if not data:
                break
            with self._lock:
                self._chunks.append(data)
            samples = np.frombuffer(data, dtype=np.int16)
            if samples.size:
                rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
                self.level = min(1.0, rms / 8000.0)
                self.peak = max(self.peak, self.level)

    def stop(self) -> str | None:
        """Stop and write a WAV. Returns None if too little audio was captured."""
        proc, self._proc = self._proc, None
        if proc is None:
            return None

        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
        if self._thread:
            self._thread.join(timeout=2)

        with self._lock:
            audio = b"".join(self._chunks)
            self._chunks = []
        self.level = 0.0

        frames = len(audio) // (SAMPLE_WIDTH * CHANNELS)
        if frames < MIN_FRAMES:
            return None

        fd, path = tempfile.mkstemp(prefix="rovoice-", suffix=".wav")
        os.close(fd)
        with wave.open(path, "wb") as out:
            out.setnchannels(CHANNELS)
            out.setsampwidth(SAMPLE_WIDTH)
            out.setframerate(SAMPLE_RATE)
            out.writeframes(audio)
        return path

    def cancel(self) -> None:
        """Abandon the recording without producing a file."""
        proc, self._proc = self._proc, None
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        with self._lock:
            self._chunks = []
        self.level = 0.0
