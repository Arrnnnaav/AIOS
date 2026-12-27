"""Speak a step aloud while its marks draw in (D189): HeyClicky's "draws while
it talks", with Windows' own SAPI voice. Speech is made on this PC; nothing is
sent anywhere. Speaking never blocks the caller, and ``stop`` cuts it off at
once, so ESC, Stop and ``--seconds`` still end a session immediately (rule 4).
"""

from __future__ import annotations

import threading
import time
import weakref

#: SpeechVoiceSpeakFlags: return at once; drop anything still being spoken.
_ASYNC, _PURGE = 1, 2


#: Every live Speaker, so talking over Orbyn can silence all of them.
_LIVE: "weakref.WeakSet" = weakref.WeakSet()


#: When Orbyn's voice was last coming out of the speakers.
_spoke = float("-inf")


def was_speaking(within: float = 0.4) -> bool:
    """Orbyn is talking, or was a moment ago: what the microphone hears now
    may be its own voice, which must never count as the person's (rule 2)."""

    return time.monotonic() - _spoke < within


def silence_all() -> None:
    """Stop whatever Orbyn is saying, everywhere (the person started to
    talk: the talk key or "Hey Bro"). Each stop only hands over; never waits."""

    for speaker in list(_LIVE):
        speaker.stop()


class Speaker:
    """One SAPI voice on its own thread. ``say`` and ``stop`` only hand the
    text over and return: creating the voice and a first ``Speak`` can wait
    while the audio device starts, and that wait must never fall on the
    Teach loop, which polls ESC every tick (D020). Every call is a no-op if
    SAPI is unavailable, so a PC without a voice still gets the drawing."""

    def __init__(self, voice=None):
        self._wake = threading.Condition()
        self._next: str | None = None  # only the newest matters: each purges
        self._sent = self._asked = 0
        self._closed = False
        self._thread = threading.Thread(
            target=self._run, args=(voice,), name="orbyn-speech", daemon=True
        )
        self._thread.start()
        _LIVE.add(self)

    def _run(self, voice) -> None:
        com = None
        if voice is None:
            try:  # the natural voice, when it is on this PC (D216)
                from ghostcursor import natural

                voice = natural.Voice() if natural.available() else None
            except Exception:
                voice = None
        if voice is None:
            try:
                import pythoncom
                import win32com.client

                pythoncom.CoInitialize()
                com = pythoncom
                voice = win32com.client.Dispatch("SAPI.SpVoice")
            except Exception:
                voice = None
        try:
            while True:
                with self._wake:
                    while self._next is None and not self._closed:
                        self._wake.wait()
                    if self._next is None:
                        return
                    text, self._next, asked = self._next, None, self._asked
                if voice is not None:
                    try:
                        voice.Speak(text, _ASYNC | _PURGE)
                    except Exception:
                        pass
                with self._wake:
                    self._sent = asked
                    self._wake.notify_all()
                self._watch(voice)
        finally:
            voice = None
            if com is not None:
                com.CoUninitialize()

    def _watch(self, voice) -> None:
        """Note that Orbyn is talking, until it ends or something else is asked."""

        global _spoke
        talking = getattr(voice, "speaking", None) or (lambda: not voice.WaitUntilDone(0))
        while True:
            try:
                if not talking():
                    return
            except Exception:  # noqa: BLE001 - no voice
                return
            _spoke = time.monotonic()
            with self._wake:
                if self._wake.wait_for(lambda: self._next is not None or self._closed, 0.1):
                    return

    def _post(self, text: str) -> None:
        with self._wake:
            self._next = text
            self._asked += 1
            self._wake.notify_all()

    def say(self, text: str) -> None:
        """Start saying TEXT, replacing whatever was being said."""

        text = " ".join(text.split())
        if text:
            self._post(text)

    def stop(self) -> None:
        self._post("")

    def wait(self, timeout: float = 2.0) -> bool:
        """True once everything asked so far has reached the voice."""

        with self._wake:
            return self._wake.wait_for(lambda: self._sent == self._asked, timeout)

    def close(self) -> None:
        """Silence the voice and let its thread end."""

        self.stop()
        _LIVE.discard(self)
        with self._wake:
            self._closed = True
            self._wake.notify_all()


def spoken(message: str) -> str:
    """The part of a Teach status line worth saying: the instruction, without
    "Step 2/5 (suggested):" or the " -- typed 4 characters" tail."""

    text = message.split(": ", 1)[-1] if message.startswith("Step ") else message
    return text.split(" -- ", 1)[0]
