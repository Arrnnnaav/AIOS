"""Talking over Orbyn: pressing the talk key or saying "Hey Bro" silences
whatever Orbyn is saying at once, so the person never waits for it to
finish. (Stopping on raw mic sound would need echo cancellation: Orbyn's
own voice would interrupt itself.)"""

from __future__ import annotations

from ghostcursor import listen, speech


class FakeVoice:
    def __init__(self):
        self.spoken = []

    def Speak(self, text, flags):  # noqa: N802 (COM name)
        self.spoken.append(text)


def test_silence_all_stops_every_live_speaker():
    a, b = speech.Speaker(FakeVoice()), speech.Speaker(FakeVoice())
    try:
        a.say("Step one: open the Insert tab")
        b.say("Step two")
        assert a.wait() and b.wait()
        speech.silence_all()
        assert a.wait() and b.wait()
        assert a._thread.is_alive()  # silenced, not closed
    finally:
        a.close(), b.close()


def test_a_closed_speaker_is_forgotten():
    s = speech.Speaker(FakeVoice())
    s.close()
    s._thread.join(2)
    speech.silence_all()  # no error for a closed one


def test_the_wake_word_and_the_talk_key_silence_orbyn(monkeypatch):
    silenced = []
    monkeypatch.setattr(speech, "silence_all", lambda: silenced.append(1))
    heard = listen.Listener(lambda text: None, say=lambda s: None, hear=lambda *a: "")
    heard.arm("Hey Bro")
    assert silenced == [1]
    heard.pressed(lambda: False)  # a tap
    assert len(silenced) >= 2
