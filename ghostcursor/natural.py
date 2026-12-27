"""A natural voice made on this PC (D216): the public-domain Piper voice
"kristin", run with the sherpa-onnx engine the wake word already uses (6 s of
speech made in 1.1 s on the owner's laptop; Kokoro took 33 s). Optional: without the model,
``speech.Speaker`` keeps Windows' own voice. Nothing said is sent or written.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from pathlib import Path

_NAME = "vits-piper-en_US-kristin-medium"
MODEL_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/{_NAME}.tar.bz2"
MODEL_SHA256 = "c2206f572df2956c50b1ae3367eebce3853c663e890cba8048cd62b1e4dbe6c7"
_FILES = ("en_US-kristin-medium.onnx", "tokens.txt")
_PURGE = 2  # SpeechVoiceSpeakFlags, as speech.py sends them


def model_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "GhostCursor" / "voice" / _NAME


def available() -> bool:
    from importlib.util import find_spec

    return all((model_dir() / f).is_file() for f in _FILES) and all(find_spec(m) for m in ("sherpa_onnx", "sounddevice"))


def install(*, download=None) -> Path:
    """Fetch the model once (about 70 MB), check it is the one expected, and
    unpack it. Safe to run again; a part of a download is never kept."""

    import tempfile

    from ghostcursor import listen_kws, policy

    if available():
        return model_dir()
    if not policy.allows("github"):
        raise ValueError("Everything stays on this computer, so the voice cannot be downloaded.")
    home = model_dir().parent
    home.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home) as temp:
        archive = Path(temp) / "voice.tar.bz2"
        try:
            (download or listen_kws._download)(MODEL_URL, archive)
        except OSError:
            raise ValueError("The voice could not be downloaded. Check the internet and try again.") from None
        with archive.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != MODEL_SHA256:
                raise ValueError("The voice that arrived is not the one expected, so it was not kept. Try again.")
        listen_kws._extract(archive, Path(temp) / "new")
        if not model_dir().exists():
            (Path(temp) / "new" / _NAME).rename(model_dir())
    return model_dir()


def sentences(text: str) -> list[str]:
    """TEXT as it should be heard: no links or list marks, a sentence at a
    time, so the first is heard while the rest is still being made."""

    text = re.sub(r"\((?:https?://[^)]*)\)|https?://\S+|[*_`#]", "", text)
    parts = re.split(r"(?<=[.!?:])\s+|\n+", re.sub(r"^\s*[-\u2022]\s*", "", text, flags=re.M))
    return [p.strip() for p in parts if re.search(r"\w", p)]


class Voice:
    """Speaks like SAPI's SpVoice, as far as ``speech.Speaker`` uses it:
    ``Speak`` returns at once, and a new one (or "") cuts off the last."""

    def __init__(self, engine=None, stream=None):
        self._engine, self._stream = engine, stream
        self._wake = threading.Condition()
        self._turn = self._done = 0
        self._text = ""
        threading.Thread(target=self._run, name="orbyn-voice", daemon=True).start()

    def Speak(self, text: str, flags: int = _PURGE) -> None:  # noqa: N802 - SAPI's name
        with self._wake:
            self._turn += 1
            self._text = text
            self._wake.notify_all()

    def _load(self):
        import sherpa_onnx as so

        d = model_dir()
        voice = so.OfflineTtsVitsModelConfig(
            model=str(d / _FILES[0]), tokens=str(d / _FILES[1]), data_dir=str(d / "espeak-ng-data")
        )
        model = so.OfflineTtsModelConfig(vits=voice, num_threads=2, provider="cpu")
        return so.OfflineTts(so.OfflineTtsConfig(model=model))

    def _play(self, samples, rate: int, turn: int) -> None:
        import numpy as np

        sound = np.asarray(samples, dtype="float32")
        if self._stream is None:
            import sounddevice as sd

            open_stream = lambda: sd.OutputStream(samplerate=rate, channels=1, dtype="float32")  # noqa: E731
        else:
            open_stream = self._stream
        with open_stream() as out:
            step = rate // 20  # a twentieth of a second, so Stop is heard at once
            for at in range(0, len(sound), step):
                if self._turn != turn:
                    out.abort()
                    return
                out.write(sound[at : at + step].reshape(-1, 1))

    def speaking(self) -> bool:
        return self._turn != self._done

    def _run(self) -> None:
        while True:
            with self._wake:
                while self._turn == self._done:
                    self._wake.wait()
                turn, text = self._turn, self._text
            for part in sentences(text):
                if self._turn != turn:
                    break
                try:
                    if self._engine is None:
                        self._engine = self._load()
                    made = self._engine.generate(part, sid=0, speed=1.0)
                    self._play(made.samples, made.sample_rate, turn)
                except Exception:  # noqa: BLE001 - no sound device: silence, not a crash
                    break
            self._done = turn
