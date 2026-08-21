"""Romanian speech to Romanian text, locally on the GPU.

Whisper large-v3 transcribes Romanian near-perfectly on this machine —
diacritics intact, and English technical terms embedded in Romanian speech
("pull request", "branch-ul de dev", "dă merge în main") preserved correctly.

It is deliberately NOT asked to translate. Measured on real dictation,
task="translate" rendered "dă merge în main" as "go to main", reading the
English git verb as the Romanian verb *a merge* (to go) — a different
instruction, undetectable downstream. Translation is a separate stage.

large-v3-turbo is also unsuitable: its distillation excluded translation data,
and it is not obviously better at Romanian transcription to justify the swap.
"""

from __future__ import annotations

import os
import site
import sys

MODEL = "large-v3"
DEVICE = "cuda"
COMPUTE_TYPE = "float16"
LANGUAGE = "ro"
BEAM_SIZE = 5


def ensure_cuda_libs() -> None:
    """Load the pip-installed CUDA libraries into this process.

    CTranslate2 needs libcublas and libcudnn, which are not installed
    system-wide here. Without them it fails at *inference* rather than at
    load, which reads as a GPU incompatibility instead of a missing
    dependency.

    Setting LD_LIBRARY_PATH from inside Python does not help: glibc resolves
    that variable when the process starts, so a later assignment is ignored.
    The libraries are therefore dlopen'd directly with RTLD_GLOBAL, which puts
    their symbols in the global namespace where CTranslate2's own dlopen finds
    them already resolved.
    """
    import ctypes
    import glob

    roots = [p for p in site.getsitepackages() + [site.getusersitepackages()]
             if os.path.isdir(p)]

    # libcublas depends on libcublasLt, so that one must be resident first.
    order = ("libcublasLt.so*", "libcublas.so*", "libcudnn*.so*")
    for pattern in order:
        for root in roots:
            for sub in ("nvidia/cublas/lib", "nvidia/cudnn/lib"):
                for path in sorted(glob.glob(os.path.join(root, sub, pattern))):
                    try:
                        ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
                    except OSError:
                        # A library that will not load is reported later by
                        # CTranslate2 with a clearer message than we can give.
                        pass


class Transcriber:
    """Holds the model resident. Loading costs ~1.3s and 5 GB of VRAM."""

    def __init__(self) -> None:
        self._model = None

    def load(self) -> None:
        if self._model is not None:
            return
        ensure_cuda_libs()
        from faster_whisper import WhisperModel

        self._model = WhisperModel(MODEL, device=DEVICE, compute_type=COMPUTE_TYPE)
        # First inference pays a one-off warmup; spend it now, not on the
        # user's first utterance.
        self._warmup()

    def _warmup(self) -> None:
        import tempfile
        import wave

        import numpy as np

        fd, path = tempfile.mkstemp(suffix=".wav")
        os.close(fd)
        try:
            with wave.open(path, "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(16000)
                out.writeframes(np.zeros(16000, dtype=np.int16).tobytes())
            # Deliberately not wrapped in try/except: a warmup failure means
            # the GPU path is broken, and it must surface here rather than on
            # the user's first utterance.
            list(self._model.transcribe(path, language=LANGUAGE)[0])
        finally:
            if os.path.exists(path):
                os.remove(path)

    @property
    def ready(self) -> bool:
        return self._model is not None

    def transcribe(self, wav_path: str) -> str:
        if self._model is None:
            raise RuntimeError("transcriber not loaded")
        segments, _ = self._model.transcribe(
            wav_path, language=LANGUAGE, task="transcribe", beam_size=BEAM_SIZE
        )
        return "".join(seg.text for seg in segments).strip()


if __name__ == "__main__":
    t = Transcriber()
    t.load()
    for arg in sys.argv[1:]:
        print(f"{arg}: {t.transcribe(arg)!r}")
