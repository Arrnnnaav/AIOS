"""Wake Orbyn hands-free (D182): say "Hey Bro", or press the hotkey
(default Ctrl+Alt+Space, ``settings.json`` "hotkey"), then speak the request.
Holding the hotkey records until it is released (hold-to-talk); a quick tap
arms the next utterance instead.

Everything is local: an energy gate finds speech, a keyword spotter and
faster-whisper ``tiny.en`` both check for the wake phrase (either alone misses
some voices, D217), ``base.en`` transcribes the
request. Audio stays in memory and is never written or sent. The request
becomes a message to Orbyn. Only the person's own direct commands are done as said
(D215, D217); anything else that acts still needs the user to approve the plan.
"""

from __future__ import annotations

import functools
import queue
import re
import threading
import time

import numpy as np

from ghostcursor.voice import RATE, filter_whisper, strip_fillers

WAKE = "hey bro"
#: What Whisper hears for "hey bro" in practice.
_WAKE_FORMS = ("hey bro", "hey bruh", "hey bra", "hey brow", "hay bro",
               "hey bros", "hey, bro", "hey brother", "heybro", "hey bruce")  # fmt: skip
DEFAULT_HOTKEY = "ctrl+alt+space"
FRAME = RATE // 50  # 20 ms
END_SILENCE_S = 0.8
MAX_UTTERANCE_S = 15.0
WAKE_MAX_S = 4.0  # longer speech is conversation, not a wake word (unless armed)
ARMED_FOR_S = 8.0  # after the wake word / hotkey, the next utterance is the request
HOLD_S = 0.35  # the hotkey still down after this is hold-to-talk, not a tap


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-z' ]", " ", text.casefold()).split()


#: Whole requests of one word; any other single word is the start of one.
ONE_WORD = {"stop", "cancel", "quiet", "mute", "unmute", "pause", "play", "resume", "next", "previous", "louder", "quieter"}


STOP_WORDS = {"stop", "stop it", "cancel", "stop now", "be quiet", "quiet", "stop talking"}


def _key(text: str) -> str:
    return " ".join(_words(text))


def wake_match(text: str) -> str | None:
    """The request after the wake phrase ("" if none), or None if the text
    does not start with it."""

    for form in _WAKE_FORMS:
        spoken = r"[\W_]+".join(re.findall(r"[a-z]+", form))
        if found := re.match(rf"[\W_]*{spoken}(?![\w'])", text, re.IGNORECASE):
            # The rest as it was said: "$40", "Q3" and "Zoe" with its accent.
            return re.sub(r"^[\s,.!?:;-]+|[\s,.!?:;-]+$", "", text[found.end() :])
    return None


class Utterances:
    """Energy-gated speech segmentation. ``feed`` 20 ms frames; returns a
    finished utterance (samples) or None. The threshold follows the noise
    floor. ponytail: plain RMS gate; transcribe() runs Silero VAD after it."""

    def __init__(
        self, *, floor: float = 0.004, end: float = END_SILENCE_S, longest: float = MAX_UTTERANCE_S
    ):
        self.floor, self.end, self.longest = floor, end, longest
        self.speech: list[np.ndarray] = []
        self.quiet = 0

    def feed(self, frame: np.ndarray) -> np.ndarray | None:
        rms = float(np.sqrt(np.mean(np.square(frame)))) if len(frame) else 0.0
        # Low, for a quiet laptop microphone; the room's own noise raises it.
        loud = rms > max(0.002, self.floor * 3)
        if not self.speech:
            if loud:
                self.speech, self.quiet = [frame], 0
            else:
                self.floor = 0.95 * self.floor + 0.05 * rms
            return None
        self.speech.append(frame)
        self.quiet = 0 if loud else self.quiet + 1
        length = len(self.speech) * len(frame) / RATE
        if self.quiet * len(frame) / RATE >= self.end or length >= self.longest:
            voiced = (len(self.speech) - self.quiet) * len(frame) / RATE
            done = np.concatenate(self.speech)
            if length >= self.longest:  # a fan came on, say: that is the floor now
                levels = [float(np.sqrt(np.mean(np.square(f)))) for f in self.speech]
                self.floor = max(self.floor, float(np.percentile(levels, 20)))
            self.speech, self.quiet = [], 0
            return done if voiced >= 0.3 else None
        return None


BUTTON_PAUSE_S = 1.3  # the microphone button waits a little longer: people think
BUTTON_WAIT_S = 10.0  # nothing said for this long: stop, and say so
DEAD_LEVEL, DEAD_S = 1e-4, 4.0  # a working microphone is never this quiet
NO_SOUND = (
    "Windows hears only silence from the microphone. It may be switched off by a "
    "key on the keyboard, or another microphone may be chosen in Windows sound settings."
)


WOKEN = "The microphone had gone quiet. Orbyn woke it up: press and speak again."


def wake_microphone() -> bool:  # pragma: no cover - needs a microphone
    """Some microphone drivers get stuck: Windows' own path gives only zeros
    until something opens the microphone directly, once (seen on the owner's
    Intel microphone array, 29 Dec 2026). Nothing heard here is kept. Says
    whether the normal path hears something afterwards."""

    import contextlib

    import sounddevice

    for n, device in enumerate(sounddevice.query_devices()):
        if device["max_input_channels"] and "WDM-KS" in sounddevice.query_hostapis(device["hostapi"])["name"]:
            with contextlib.suppress(Exception), sounddevice.InputStream(
                device=n, channels=min(2, device["max_input_channels"]), samplerate=int(device["default_samplerate"]), callback=lambda *_: None
            ):  # fmt: skip
                time.sleep(0.2)
    with contextlib.suppress(Exception):
        heard = sounddevice.rec(RATE, samplerate=RATE, channels=1, dtype="float32")
        sounddevice.wait()
        return float(np.max(np.abs(heard))) >= DEAD_LEVEL
    return False


def record_utterance(stop, *, frames=None) -> np.ndarray:
    """What is said after the microphone button is pressed: it ends by itself
    when the person pauses, or at ``stop()``. ``frames`` replaces the
    microphone in tests."""

    own, dead = frames is None, False
    if frames is None:  # pragma: no cover - needs a microphone
        import sounddevice

        heard: queue.Queue = queue.Queue()

        def microphone():
            with sounddevice.InputStream(
                samplerate=RATE, channels=1, dtype="float32", blocksize=FRAME,
                callback=lambda data, *_: heard.put(data[:, 0].copy()),
            ):  # fmt: skip
                while True:
                    try:
                        yield heard.get(timeout=0.2)
                    except queue.Empty:
                        yield np.zeros(0, "float32")  # look at stop() again

        frames = microphone()
    gate, waited, loudest = Utterances(end=BUTTON_PAUSE_S, longest=30.0), 0.0, 0.0
    deadline = time.monotonic() + 45  # a microphone that sends nothing ends too
    try:
        for frame in frames:
            if stop() or time.monotonic() > deadline:
                break
            if not len(frame):
                continue
            done = gate.feed(frame)
            if done is not None:
                return done
            waited = 0.0 if gate.speech else waited + len(frame) / RATE
            loudest = max(loudest, float(np.max(np.abs(frame))))
            if waited >= DEAD_S and loudest < DEAD_LEVEL:
                dead = True
                break
            if waited >= BUTTON_WAIT_S:
                break
    finally:
        frames.close()  # the microphone is let go at once
    if dead:
        raise ValueError(WOKEN if own and wake_microphone() else NO_SOUND)
    return np.concatenate(gate.speech) if gate.speech else np.zeros(0, "float32")


@functools.lru_cache(maxsize=2)
def _model(name: str):
    from faster_whisper import WhisperModel

    from ghostcursor import policy

    try:  # what is on this computer first: no network call to load it
        return WhisperModel(name, device="cpu", compute_type="int8", local_files_only=True)
    except Exception:  # noqa: BLE001 - not here yet
        pass
    try:
        # Offline, or a provider list without it: never download.
        if not policy.allows("huggingface"):
            raise FileNotFoundError(f"the {name} speech model is not on this computer")
        return WhisperModel(name, device="cpu", compute_type="int8", local_files_only=False)
    except Exception:
        if name == "tiny.en":
            raise
        # The better model is not here and cannot be fetched: the small one
        # that hears "Hey Bro" can still write a request down.
        return WhisperModel("tiny.en", device="cpu", compute_type="int8", local_files_only=True)


def boosted(samples: np.ndarray) -> np.ndarray:
    """A quiet microphone made loud enough to be understood."""

    if not len(samples):
        return samples
    peak = float(np.percentile(np.abs(samples), 99.5))  # one click is not the level
    return np.clip(samples * min(30.0, max(1.0, 0.5 / max(peak, 1e-6))), -1, 1).astype("float32")


@functools.lru_cache(maxsize=1)
def _tone() -> bytes:
    """Two short soft notes, as a WAV in memory."""

    import io
    import wave

    t = np.arange(int(RATE * 0.07)) / RATE
    fade = np.minimum(1, np.minimum(t, t[::-1]) / 0.012)
    notes = np.concatenate([np.sin(2 * np.pi * f * t) * fade for f in (660, 880)])
    out = io.BytesIO()
    with wave.open(out, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(RATE)
        file.writeframes((notes * 5000).astype("<i2").tobytes())
    return out.getvalue()


def chime() -> None:
    """Orbyn heard its name. Shorter than speech, so it is never taken for it."""

    import winsound

    def play():
        try:
            winsound.PlaySound(_tone(), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        except RuntimeError:
            pass  # no speaker: the screen says Listening too

    threading.Thread(target=play, daemon=True).start()


def transcribe(samples: np.ndarray, model: str = "base.en", prompt: str = "") -> str:
    # Silero VAD (bundled with faster-whisper) drops room noise before Whisper
    # can read it as words: live, noise became "die somewhere." without it.
    segments, _ = _model(model).transcribe(
        boosted(samples), language="en", beam_size=1, initial_prompt=prompt or None, vad_filter=True
    )
    segments = list(segments)
    text = " ".join(s.text.strip() for s in segments)
    return strip_fillers(
        filter_whisper(text, [vars(s) for s in segments], len(samples) / RATE)
    )


def parse_hotkey(text: str) -> tuple[int, int]:
    """``ctrl+alt+space`` -> (RegisterHotKey modifiers, virtual key)."""

    from ghostcursor.harness.act import vk_of

    mods = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
    names = [n for n in text.replace(" ", "").casefold().split("+") if n]
    if not names or names[-1] in mods or not all(n in mods for n in names[:-1]):
        raise ValueError(f"hotkey {text!r} needs modifiers then one key")
    modifiers = 0x4000  # MOD_NOREPEAT
    for name in names[:-1]:
        modifiers |= mods[name]
    if modifiers == 0x4000:
        raise ValueError("a hotkey needs at least one of ctrl, alt, shift, win")
    return modifiers, vk_of(names[-1])


class Listener:
    """Calls ``on_request(text)`` after "Hey Bro ..." or the hotkey."""

    def __init__(
        self,
        on_request,
        *,
        say=print,
        hotkey: str | None = DEFAULT_HOTKEY,
        wake: bool = True,
        clock=time.monotonic,
        hear=transcribe,
        sound=lambda: None,
        own_voice=None,
    ):
        from ghostcursor import speech

        self.on_request, self.say, self.clock, self.hear = on_request, say, clock, hear
        self.hotkey, self.wake, self.sound = hotkey, wake, sound
        self.armed_until = 0.0
        #: Frames from the open microphone while the hotkey is held, else None.
        self.held: list[np.ndarray] | None = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._hotkey_thread_id = 0
        #: The streaming keyword spotter, built lazily in _mic when available
        #: (D185 fast path). None means the Whisper wake path is used.
        self._kws = None
        self._kws_tried = False
        #: It spotted the wake words inside the utterance now being said.
        self._spotted = False
        #: Orbyn itself was talking during that utterance.
        self.own_voice, self._own = own_voice or speech.was_speaking, False
        self._gate = Utterances()
        self._level, self._silent_s = 0.02, 0.0
        self._wakes, self._reopen, self._told = 0, False, False

    # --- decisions (pure enough to test) ---------------------------------

    def arm(self, why: str) -> None:
        from ghostcursor import speech

        speech.silence_all()  # the person is talking: Orbyn stops mid-sentence
        self.armed_until = self.clock() + ARMED_FOR_S
        self.sound()
        self.say(f"Listening ({why})… say what you need.")

    def pressed(self, down, why: str = "hotkey") -> None:
        """The hotkey went down; ``down()`` says whether it still is. Held:
        record until release and send it. Tapped: arm the next utterance."""

        from ghostcursor import speech

        speech.silence_all()  # key down: talk over whatever Orbyn is saying
        start = self.clock()
        self.held = []  # from key-down: the first words come during the tap wait
        while down() and self.clock() - start < HOLD_S:
            time.sleep(0.02)
        if self.clock() - start < HOLD_S:
            self.held = None
            self.arm(why)
            return
        self.say("Listening (hold)… release to send.")
        try:
            while down() and self.clock() - start < MAX_UTTERANCE_S and not self._stop.is_set():
                time.sleep(0.02)
        finally:
            frames, self.held = self.held, None
        samples = np.concatenate(frames) if frames else np.zeros(0, "float32")
        try:
            text = self.hear(samples) if len(samples) >= RATE * 0.3 else ""
        except Exception as exc:  # a model load failure must not end the hotkey
            self.say(f"Voice unavailable: {exc}")
            return
        if text:
            self.on_request(text)
        else:
            self.say("Didn't catch that.")

    def utterance(self, samples: np.ndarray) -> None:
        seconds = len(samples) / RATE
        spotted, self._spotted = self._spotted, False
        own, self._own = self._own, False
        if own:
            if not self.wake and self.clock() >= self.armed_until:
                return
            # Partly or wholly Orbyn reading a reply aloud, and a reply can say
            # anything. Only its name and "stop" are taken from it.
            text = self.hear(samples, "tiny.en")
            rest = wake_match(text)
            if _key(text if rest is None else rest) in STOP_WORDS:
                self.on_request("stop")
            elif rest == "" and self.clock() >= self.armed_until:
                self.arm("Hey Bro")
            elif rest is not None or self.clock() < self.armed_until:
                self.say("Orbyn was still talking. Say it again, please.")
            return
        if self.clock() < self.armed_until:
            until, self.armed_until = self.armed_until, 0.0
            text = self.hear(samples)
            if not text:  # a cough or the chime: still listening
                self.armed_until = until
                return
            # KWS arms while the wake words are still being spoken, so this
            # utterance can be "Hey Bro" itself: never send that as a request.
            rest = wake_match(text)
            if rest is None and spotted:
                # "Um, hey bro ...": the wake words are in here, not at the start.
                said = text.split()
                rest = next((r for i in range(1, min(5, len(said))) if (r := wake_match(" ".join(said[i:]))) is not None), None)
                if rest is None and len(said) > 3:
                    self.say("That did not sound like Hey Bro.")
                    return  # "Okay bro whatever ...": talk that was not for Orbyn
                rest = rest or ""
            if rest is not None and len(rest.split()) < 2 and _key(rest) not in ONE_WORD:
                self.armed_until = self.clock() + ARMED_FOR_S  # it has chimed already
                return
            text = rest if rest is not None else text
            if text:
                self.on_request(text)
            return
        if not self.wake:
            return
        # Also with the spotter on: it misses some voices completely (D217).
        # No initial prompt: Whisper drops a prompted phrase as "already said".
        heard = self.hear(samples[: int(RATE * WAKE_MAX_S)], "tiny.en")
        rest = wake_match(heard)
        if rest is None:
            return
        if seconds > WAKE_MAX_S:  # the whole request in one breath
            full = self.hear(samples)
            whole = wake_match(full)
            if whole is None:  # the long pass heard the wake words differently:
                # drop as many leading words as the wake took in the short pass
                wake_words = len(_words(heard)) - len(rest.split())
                whole = " ".join(full.split()[wake_words:])
            rest = whole
        if len(rest.split()) >= 2 or _key(rest) in ONE_WORD:
            self.on_request(rest)
        else:
            self.arm("Hey Bro")

    # --- threads ---------------------------------------------------------

    def start(self) -> None:
        # Warm the wake model in the background so the FIRST "Hey Bro" is not
        # slow (a cold faster-whisper load is seconds; warmed it is ~instant).
        self._threads.append(threading.Thread(target=self._warm, daemon=True))
        # The microphone also carries the request after the hotkey.
        self._threads.append(threading.Thread(target=self._mic, daemon=True))
        if self.hotkey:
            self._threads.append(threading.Thread(target=self._keys, daemon=True))
        for thread in self._threads:
            thread.start()

    def _warm(self) -> None:
        import numpy as np

        try:
            self.hear(np.zeros(RATE // 2, "float32"), "tiny.en")  # load tiny.en now
            self.hear(np.zeros(RATE // 2, "float32"))  # and the one for requests
        except Exception:
            pass  # a warm-up failure never stops listening

    def stop(self) -> None:
        self._stop.set()
        if self._hotkey_thread_id:
            import win32api
            import win32con
            import pywintypes

            try:
                win32api.PostThreadMessage(self._hotkey_thread_id, win32con.WM_QUIT, 0, 0)
            except pywintypes.error as exc:
                if exc.args[0] != 1444:  # hotkey thread has already exited
                    raise

    def frame(self, frame: np.ndarray, own: bool | None = None) -> None:
        """20 ms from the microphone. ``own``: Orbyn was talking when it was
        recorded, which can be seconds before it is looked at here."""

        own = self.own_voice() if own is None else own
        held = self.held
        if held is not None:  # hold-to-talk owns the microphone
            if not own:
                held.append(frame)
            return
        peak = float(np.abs(frame).max())
        if peak >= DEAD_LEVEL:
            self._silent_s, self._wakes = 0.0, 0
        else:
            self._silent_s += len(frame) / RATE
        if self._silent_s >= (10 if self._wakes < 2 else 300):
            # Dead, not only a quiet room: wake it. Still dead: say so once, and
            # try again now and then.
            self._silent_s, self._reopen, self._wakes = 0.0, True, self._wakes + 1
            if self._wakes == 2 and not self._told:
                self._told = True
                self.say(NO_SOUND)
        if self.wake and self._kws is not None and self.clock() >= self.armed_until:
            # The spotter needs an even level; a quiet microphone is raised.
            self._level = max(self._level * 0.998, peak, 0.01)
            try:
                if self._kws.feed(frame * min(30.0, 0.5 / self._level)):
                    self.arm("Hey Bro")
                    self._spotted = bool(self._gate.speech)
            except Exception:
                self._kws = None  # a KWS fault drops to Whisper wake
        done = self._gate.feed(frame)
        if self._gate.speech or done is not None:
            self._own = self._own or own
        else:  # nothing being said, or too short to count
            self._own = self._spotted = False
        if done is not None:
            try:
                self.utterance(done)
            except Exception as exc:  # a model load failure, say
                self.say(f"Voice unavailable: {exc}")

    def _mic(self) -> None:  # pragma: no cover - needs a microphone
        import sounddevice

        frames: queue.Queue = queue.Queue()
        if self.wake and not self._kws_tried:
            self._kws_tried = True
            try:
                import ghostcursor.listen_kws as kws

                if kws.available():
                    self._kws = kws.Detector()
                    self.say('Fast wake word ready — say "Hey Bro".')
            except Exception:
                self._kws = None  # fall back to the Whisper wake path
        try:
            while not self._stop.is_set():
                with sounddevice.InputStream(
                    samplerate=RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=FRAME,
                    callback=lambda data, *_: frames.put((data[:, 0].copy(), self.own_voice())),
                ):
                    while not self._stop.is_set() and not self._reopen:
                        try:
                            frame, own = frames.get(timeout=0.2)
                        except queue.Empty:
                            continue
                        self.frame(frame, own)
                if self._reopen:
                    wake_microphone()
                    self._reopen = False
        except Exception as exc:
            self.say(f"Microphone unavailable: {exc}")

    def _keys(self) -> None:  # pragma: no cover - needs a desktop session
        import ctypes
        from ctypes import wintypes

        import win32api

        user32 = ctypes.windll.user32
        modifiers, vk = parse_hotkey(self.hotkey)
        self._hotkey_thread_id = win32api.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, 1, modifiers, vk):
            self.say(f"Hotkey {self.hotkey} is taken by another app.")
            return
        message = wintypes.MSG()
        try:
            while (
                not self._stop.is_set()
                and user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0
            ):
                if message.message == 0x0312:  # WM_HOTKEY
                    # Reads the key state only; nothing is synthesised.
                    self.pressed(lambda: user32.GetAsyncKeyState(vk) & 0x8000, self.hotkey)
        finally:
            user32.UnregisterHotKey(None, 1)
