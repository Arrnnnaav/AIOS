"""'Hey Bro' and the hotkey (D182): the wake phrase is recognised in the forms
Whisper produces; a request in the same breath is sent, a bare wake word arms
the next utterance; nothing is sent without the wake word or the hotkey."""

from __future__ import annotations

import numpy as np
import pytest

from ghostcursor import listen, settings
from ghostcursor.listen import RATE, Listener, Utterances, parse_hotkey, wake_match


@pytest.mark.parametrize(
    "text, rest",
    [
        ("Hey Bro, copy the totals into my email.", "copy the totals into my email"),
        ("hey bruh open excel", "open excel"),
        ("Hey bro.", ""),
        ("Hey brother can you help", "can you help"),
        ("I said hey bro to him", None),
        ("Hello world", None),
        ("heybro", ""),
    ],
)
def test_wake_match(text, rest):
    assert wake_match(text) == rest


def _tone(seconds, amp):
    return (amp * np.ones(int(RATE * seconds))).astype("float32")


def test_utterances_split_on_silence_and_skip_blips():
    gate = Utterances()
    audio = np.concatenate(
        [
            _tone(0.5, 0.001),
            _tone(1.0, 0.1),
            _tone(1.0, 0.001),
            _tone(0.05, 0.1),
            _tone(1.0, 0.001),
        ]  # fmt: skip
    )
    found = []
    for i in range(0, len(audio), listen.FRAME):
        done = gate.feed(audio[i : i + listen.FRAME])
        if done is not None:
            found.append(len(done) / RATE)
    assert len(found) == 1 and 1.5 <= found[0] <= 2.0  # the blip is dropped


def _frames(*parts):
    audio = np.concatenate(parts)
    return (audio[i : i + listen.FRAME] for i in range(0, len(audio), listen.FRAME))


def test_the_microphone_button_stops_by_itself_when_the_person_pauses():
    """One press, talk, done: a short breath does not end it, a pause does."""

    frames = _frames(_tone(0.5, 0.001), _tone(1.0, 0.1), _tone(1.0, 0.001), _tone(1.0, 0.1), _tone(9.0, 0.001))
    said = listen.record_utterance(lambda: False, frames=frames)
    assert 3.0 <= len(said) / RATE <= 4.6
    assert next(frames, None) is None  # the microphone was let go


def test_pressing_the_button_again_keeps_what_was_said():
    looks = iter([False] * 60 + [True])
    said = listen.record_utterance(lambda: next(looks), frames=_frames(_tone(5.0, 0.1)))
    assert 1.0 <= len(said) / RATE <= 1.3


def test_nobody_speaking_ends_and_a_dead_microphone_is_named():
    assert len(listen.record_utterance(lambda: False, frames=_frames(_tone(60.0, 0.001)))) == 0
    with pytest.raises(ValueError, match="only silence"):
        listen.record_utterance(lambda: False, frames=_frames(_tone(60.0, 0.00003)))


@pytest.mark.parametrize("works, said", [(True, "Orbyn woke it up"), (False, "only silence")])
def test_the_microphone_button_wakes_a_stuck_microphone(monkeypatch, works, said):
    import sys
    from types import SimpleNamespace

    class Stuck:
        def __init__(self, callback, **_kw):
            self.callback = callback

        def __enter__(self):
            for _ in range(int(5 * RATE / listen.FRAME)):
                self.callback(np.zeros((listen.FRAME, 1), "float32"))

        def __exit__(self, *_):
            closed.append(True)

    closed = []
    monkeypatch.setitem(sys.modules, "sounddevice", SimpleNamespace(InputStream=Stuck))
    monkeypatch.setattr(listen, "wake_microphone", lambda: closed == [True] and works)  # let go first
    with pytest.raises(ValueError, match=said):
        listen.record_utterance(lambda: False)


def test_without_the_better_model_the_small_one_writes_the_request(monkeypatch):
    import sys
    import types

    def whisper(name, **_kw):
        if name != "tiny.en":
            raise OSError("not on this computer")
        return name

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=whisper))
    listen._model.cache_clear()
    try:
        assert listen._model("base.en") == "tiny.en"
    finally:
        listen._model.cache_clear()


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def _listener(heard):
    sent, clock = [], Clock()
    replies = iter(heard)
    listener = Listener(
        sent.append, say=lambda s: None, clock=clock, hear=lambda *a: next(replies)
    )
    return listener, sent, clock


def test_a_request_in_one_breath_is_sent():
    listener, sent, _ = _listener(["Hey bro open the budget sheet"])
    listener.utterance(_tone(2.0, 0.1))
    assert sent == ["open the budget sheet"]


def test_a_bare_wake_word_arms_the_next_utterance_until_it_expires():
    listener, sent, clock = _listener(["Hey bro", "paste it into word", "stray talk"])
    listener.utterance(_tone(0.6, 0.1))
    assert sent == []
    listener.utterance(_tone(2.0, 0.1))
    assert sent == ["paste it into word"]
    clock.now = 100.0
    listener.utterance(_tone(2.0, 0.1))  # not armed, no wake word
    assert sent == ["paste it into word"]


def test_the_hotkey_arms_without_a_wake_word():
    listener, sent, _ = _listener(["summarise this page"])
    listener.arm("ctrl+alt+space")
    listener.utterance(_tone(2.0, 0.1))
    assert sent == ["summarise this page"]


def test_stopping_after_hotkey_thread_exits_does_not_crash(monkeypatch):
    import pywintypes
    import win32api

    listener = Listener(lambda text: None, hotkey="ctrl+alt+space")
    listener._hotkey_thread_id = 123

    def dead_thread(*_args):
        raise pywintypes.error(1444, "PostThreadMessage", "Invalid thread identifier.")

    monkeypatch.setattr(win32api, "PostThreadMessage", dead_thread)
    listener.stop()
    assert listener._stop.is_set()


def test_with_the_wake_word_off_only_the_hotkey_listens():
    listener, sent, _ = _listener(["Hey bro open excel"])
    listener.wake = False
    listener.utterance(_tone(2.0, 0.1))
    assert sent == []


def test_hotkey_parsing():
    assert parse_hotkey("ctrl+alt+space") == (0x4000 | 0x2 | 0x1, 0x20)
    assert parse_hotkey("Win+Shift+O") == (0x4000 | 0x8 | 0x4, ord("O"))
    for bad in ("space", "ctrl+alt", "ctrl+banana", "", "hyper+x"):
        with pytest.raises(ValueError):
            parse_hotkey(bad)


def test_listening_settings(tmp_path):
    path = tmp_path / "s.json"
    assert settings.listening(path) == (True, "ctrl+alt+space")
    path.write_text('{"wake_word": false, "hotkey": "ctrl+shift+o"}')
    assert settings.listening(path) == (False, "ctrl+shift+o")
    path.write_text('{"hotkey": ""}')
    assert settings.listening(path) == (True, None)


def test_a_heard_request_becomes_a_message(tmp_path):
    from ghostcursor.workspace.app import App
    from tests.test_workspace_handoff import _ws

    app = App("voice", make_workspace=lambda: _ws(tmp_path, "voice"))
    try:
        app.heard("make me a plan for the deck")
        for _ in range(100):
            if app.state()["turns"]:
                break
            import time

            time.sleep(0.05)
        assert app.state()["turns"][0]["text"] == "make me a plan for the deck"
    finally:
        app.close()


def test_kws_availability_is_graceful(monkeypatch, tmp_path):
    """available() is a plain bool; a missing model or package never raises."""
    from ghostcursor import listen_kws

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))  # empty -> no model
    assert listen_kws.available() is False


def test_whisper_also_checks_for_the_wake_words_when_the_spotter_is_on():
    """The spotter alone misses some voices completely, measured (D217)."""
    sent = []
    listener = Listener(sent.append, say=lambda s: None, clock=Clock(),
                        hear=lambda *a: "hey bro do it")  # fmt: skip
    listener._kws = object()  # pretend the fast path is active
    listener.utterance(_tone(2.0, 0.1))  # not armed: the spotter missed it
    assert sent == ["do it"]


@pytest.mark.interactive
def test_kws_detector_fires_on_spoken_hey_bro(tmp_path):
    import wave

    from ghostcursor import listen_kws

    if not listen_kws.available():
        pytest.skip("KWS model not installed")
    try:
        import win32com.client
    except Exception:
        pytest.skip("no SAPI")

    def speak(text):
        out = str(tmp_path / "k.wav")
        st = win32com.client.Dispatch("SAPI.SpFileStream")
        fmt = win32com.client.Dispatch("SAPI.SpAudioFormat"); fmt.Type = 18
        st.Format = fmt; st.Open(out, 3)
        v = win32com.client.Dispatch("SAPI.SpVoice"); v.AudioOutputStream = st
        v.Speak(text); st.Close()
        with wave.open(out) as w:
            return (np.frombuffer(w.readframes(w.getnframes()), "int16") / 32768.0).astype("float32")

    def fired(phrase):
        det = listen_kws.Detector()
        a = speak(phrase)
        return any(det.feed(a[i : i + 1600]) for i in range(0, len(a), 1600))

    assert fired("Hey Bro")
    assert not fired("open the settings")


def test_kws_install_places_model_and_writes_keyword_file(tmp_path, monkeypatch):
    """install() downloads+extracts the model and writes hey-bro.txt from the
    model's own BPE tokenizer. IO is injected; no network, no real model."""

    import tarfile

    from ghostcursor import listen_kws

    model = tmp_path / listen_kws._MODEL_DIR_NAME
    monkeypatch.setattr(listen_kws, "model_dir", lambda: model)

    def fake_download(url, dest):
        assert url == listen_kws.MODEL_URL
        # a tar whose single top dir matches the model dir name, holding tokens
        staged = tmp_path / "staged" / listen_kws._MODEL_DIR_NAME
        staged.mkdir(parents=True)
        (staged / "tokens.txt").write_text("a 1\n", encoding="utf-8")
        (staged / "bpe.model").write_bytes(b"x")
        with tarfile.open(dest, "w:bz2") as t:
            t.add(staged, arcname=listen_kws._MODEL_DIR_NAME)

    class FakeSP:
        def __init__(self, bpe):
            assert bpe.name == "bpe.model"

        def encode(self, text, out_type=str):
            assert text == "HEY BRO"
            return ["▁HEY", "▁B", "RO"]

    out = listen_kws.install(download=fake_download, load_sp=FakeSP)
    assert out == model and (model / "tokens.txt").exists()
    assert (model / "hey-bro.txt").read_text(encoding="utf-8").strip() == "▁HEY ▁B RO :2.0"


def test_kws_keyword_fallback_when_tokenizer_missing(tmp_path, monkeypatch):
    from ghostcursor import listen_kws

    model = tmp_path / listen_kws._MODEL_DIR_NAME
    model.mkdir(parents=True)
    (model / "tokens.txt").write_text("a 1\n", encoding="utf-8")  # model already present
    monkeypatch.setattr(listen_kws, "model_dir", lambda: model)

    def boom(_bpe):
        raise RuntimeError("no sentencepiece")

    listen_kws.install(download=lambda u, d: None, load_sp=boom)
    note = (model / "hey-bro.txt").read_text(encoding="utf-8")
    assert "Could not auto-generate" in note  # clear guidance, never a wrong keyword


def test_transcribe_drops_non_speech_before_whisper(monkeypatch):
    import ghostcursor.listen as listen

    seen = {}

    class Model:
        def transcribe(self, samples, **kw):
            seen.update(kw)
            return [], None

    monkeypatch.setattr(listen, "_model", lambda name: Model())
    assert listen.transcribe(np.zeros(16000, "float32")) == ""
    assert seen["vad_filter"] is True  # noise never reaches Whisper as words


def test_holding_the_hotkey_records_until_release_and_a_tap_arms():
    listener, sent, clock = _listener(["book the room"])
    said = []
    listener.say = said.append

    def tap():
        clock.now += 0.1
        return clock.now < 0.2

    listener.pressed(tap)
    assert listener.armed_until > clock.now and sent == []  # a tap keeps the armed window

    listener.armed_until = 0.0
    start = clock.now

    def hold():
        clock.now += 0.1
        if listener.held is not None:
            listener.held.append(np.full(1600, 0.1, "float32"))  # the mic thread's frames
        return clock.now - start < 1.5

    listener.pressed(hold)
    assert sent == ["book the room"] and listener.held is None
    assert listener.armed_until == 0.0  # hold-to-talk does not also arm
    assert said[-1].startswith("Listening (hold)")

    start = clock.now

    def silent_hold():
        clock.now += 0.2
        return clock.now - start < 1.0  # held, but the microphone gave nothing

    listener.pressed(silent_hold)
    assert sent == ["book the room"] and said[-1] == "Didn't catch that."


def test_words_said_during_the_tap_wait_are_kept():
    listener, sent, clock = _listener([])
    heard = []
    listener.hear = lambda samples, *a: heard.append(len(samples)) or "go"
    start = clock.now

    def hold():
        clock.now += 0.1
        if listener.held is not None:
            listener.held.append(np.full(1600, 0.1, "float32"))
        return clock.now - start < 1.0

    listener.pressed(hold)
    assert heard[0] >= 1600 * 10  # every 0.1 s from key-down, the first 0.35 s too


def test_a_speech_failure_is_said_and_the_hotkey_lives_on():
    listener, sent, clock = _listener([])
    said = []
    listener.say = said.append

    def boom(*a):
        raise RuntimeError("no model")

    listener.hear = boom
    start = clock.now

    def hold():
        clock.now += 0.1
        if listener.held is not None:
            listener.held.append(np.full(1600, 0.1, "float32"))
        return clock.now - start < 1.0

    listener.pressed(hold)  # does not raise
    assert said[-1] == "Voice unavailable: no model" and sent == []


def test_a_long_request_never_carries_the_wake_words():
    from ghostcursor.listen import WAKE_MAX_S

    # the short pass hears the wake; the long pass hears it another way
    listener, sent, _ = _listener(["Hey bro open", "A bro, open the budget sheet now"])
    listener.utterance(_tone(WAKE_MAX_S + 2.0, 0.1))
    assert sent == ["open the budget sheet now"]


def test_an_armed_utterance_that_is_only_the_wake_phrase_is_not_sent():
    # KWS arms while "Hey Bro" is still being said: that utterance is the
    # wake phrase itself, and the request comes after it.
    listener, sent, _ = _listener(["Hey bro", "hey bro open the budget", "open mail"])
    listener.arm("Hey Bro")
    listener.utterance(_tone(0.6, 0.1))
    assert sent == []
    listener.utterance(_tone(2.0, 0.1))
    assert sent == ["open the budget"]


def test_a_comment_only_keywords_file_is_not_an_installed_wake_word(monkeypatch, tmp_path):
    import sys
    import types

    from ghostcursor import listen_kws

    monkeypatch.setitem(sys.modules, "sherpa_onnx", types.ModuleType("sherpa_onnx"))
    monkeypatch.setattr(listen_kws, "model_dir", lambda: tmp_path)
    (tmp_path / "tokens.txt").write_text("x 1\n", encoding="utf-8")
    (tmp_path / "hey-bro.txt").write_text("# Could not auto-generate\n", encoding="utf-8")
    assert listen_kws.available() is False
    (tmp_path / "hey-bro.txt").write_text("▁HEY ▁B RO :2.0\n", encoding="utf-8")
    assert listen_kws.available() is True
