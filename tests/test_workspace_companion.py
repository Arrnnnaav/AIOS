"""The cursor companion: Orbyn's face beside the OS pointer (D212). It says only generic state and never takes a position
from anything but the pointer."""

import ctypes
import threading
import time
import types

import pytest

from ghostcursor.workspace import companion as companion_module
from ghostcursor.workspace.companion import (
    OFFSET,
    OPEN_STEPS,
    WAITING,
    Companion,
    Endings,
    beat,
    gaze,
    label,
    placement,
    render,
    size_px,
)

SIZE = (132, 28)


def _app(busy=""):
    return types.SimpleNamespace(busy=busy, _job_lock=threading.RLock())


def _listener(held=None, armed_until=0.0, now=100.0):
    return types.SimpleNamespace(held=held, armed_until=armed_until, clock=lambda: now)


def test_label_is_generic_state_only():
    assert label(_app(), None) is None
    assert label(_app(), _listener()) is None
    assert label(_app(), _listener(held=[])) == "Listening"  # hold-to-talk
    assert (
        label(_app(), _listener(armed_until=101.0)) == "Listening"
    )  # Talk / wake word
    assert label(_app(), _listener(armed_until=100.0)) is None  # the window has passed
    assert label(_app("Thinking"), None) == "Thinking"
    assert label(_app("Researching"), _listener()) == "Researching"
    assert label(_app("Thinking"), _listener(held=[])) == "Listening"
    assert label(_app("book flights to my sister's"), None) == "Working"  # never a goal


def test_label_hides_over_a_full_screen_app():
    assert label(_app("Thinking"), _listener(held=[]), fullscreen=True) is None
    assert label(_app("Thinking"), None, fullscreen=False) == "Thinking"


def test_the_badge_window_is_click_through_and_never_takes_focus():
    import win32con

    for flag in (
        win32con.WS_EX_LAYERED,
        win32con.WS_EX_TRANSPARENT,
        win32con.WS_EX_TOPMOST,
        win32con.WS_EX_TOOLWINDOW,
        win32con.WS_EX_NOACTIVATE,
    ):
        assert companion_module.EX_STYLE & flag, flag
    assert companion_module.WDA_EXCLUDEFROMCAPTURE == 0x11


def test_placement_sits_beside_the_pointer_and_stays_on_the_work_area():
    work = (0, 0, 1920, 1040)
    assert placement((500, 400), SIZE, work) == (500 + OFFSET[0], 400 + OFFSET[1])
    right = placement((1910, 400), SIZE, work)
    assert right == (1910 - OFFSET[0] - SIZE[0], 400 + OFFSET[1])
    bottom = placement((500, 1035), SIZE, work)
    assert bottom == (500 + OFFSET[0], 1035 - OFFSET[1] - SIZE[1])
    exact = placement(
        (1920 - OFFSET[0] - SIZE[0], 1040 - OFFSET[1] - SIZE[1]), SIZE, work
    )
    assert exact == (1920 - SIZE[0], 1040 - SIZE[1])  # fits exactly: not flipped
    assert placement((90, 10), SIZE, (0, 0, 100, 1000)) == (0, 10 + OFFSET[1])  # too narrow: clamped
    second = (1920, 0, 3840, 1080)  # a monitor to the right
    assert placement((1925, 5), SIZE, second) == (1925 + OFFSET[0], 5 + OFFSET[1])


def test_an_open_question_and_an_ending_are_said():
    app = _app("Acting")
    app.status = ["[act] step 2"]
    assert label(app, None) == "Acting"
    for line in ("[approve] 1. Click Save", "[confirm_risk] Delete?"):
        app.status.append(line)
        assert label(app, None) == WAITING, line
    app.status.append("[act] step 3")
    assert label(app, None) == "Acting"
    assert label(_app(), None, idle=True, ended="Done") == "Done"
    assert label(_app("Thinking"), None, ended="Done") == "Thinking"
    assert label(_app(), _listener(held=[]), ended="Done") == "Listening"
    assert label(_app(), None, ended="Done", fullscreen=True) is None


def test_a_run_says_how_it_ended_for_a_moment():
    for state, said in (("finished", "Done"), ("stopped", "Stopped"), ("failed", "Could not finish"), ("odd", "")):
        app, ends = _app("Acting"), Endings()
        app.activity = [{"label": "Acting", "state": state}]
        assert ends.look(app, 10.0) == ""
        app.busy = ""
        assert ends.look(app, 12.0) == said and ends.look(app, 14.0) == said
        assert ends.look(app, 14.6) == ""
    app, ends = _app("Opening"), Endings()  # over in a blink: nothing to say
    app.activity = [{"label": "Opening", "state": "finished"}]
    ends.look(app, 10.0)
    app.busy = ""
    assert ends.look(app, 10.5) == ""
    assert Endings().look(_app(), 5.0) == ""  # nothing has run


def test_the_face_looks_at_the_pointer():
    assert gaze((100, 100), (80, 80)) == (-1, -1)
    assert gaze((100, 100), (200, 101)) == (1, 0)
    assert gaze((100, 100), (100, 100)) == (0, 0)
    badge = object.__new__(Companion)
    badge.text, badge.flip, badge.at, badge.pointer = "", False, None, None
    assert badge.look() == (-1, -1)
    badge.at, badge.pointer = (110, 112), (100, 100)
    assert badge.look() == (-1, -1)
    badge.pointer = (900, 130)  # flung to the right: it looks after it
    assert badge.look() == (1, 0)


def test_companion_position_comes_only_from_the_pointer():
    """Rule 3: nothing in the module accepts a point from a caller other than
    the cursor callable the island hands it."""
    import inspect

    source = inspect.getsource(companion_module)
    assert "self.cursor()" in source
    assert "def show(self, text: str | None)" in source  # a label, never a point


@pytest.mark.interactive
def test_native_companion_is_click_through_follows_and_hides():
    import win32con
    import win32gui

    at = [(400, 300)]
    companion = Companion(lambda: at[0])
    try:
        style = win32gui.GetWindowLong(companion.hwnd, win32con.GWL_EXSTYLE)
        for flag in (
            win32con.WS_EX_LAYERED,
            win32con.WS_EX_TRANSPARENT,
            win32con.WS_EX_TOPMOST,
            win32con.WS_EX_TOOLWINDOW,
            win32con.WS_EX_NOACTIVATE,
        ):
            assert style & flag
        affinity = ctypes.c_uint(0)
        ctypes.windll.user32.GetWindowDisplayAffinity(
            companion.hwnd, ctypes.byref(affinity)
        )
        assert affinity.value == companion_module.WDA_EXCLUDEFROMCAPTURE
        assert not win32gui.IsWindowVisible(companion.hwnd)
        companion.show("Thinking")
        assert win32gui.IsWindowVisible(companion.hwnd)
        assert win32gui.GetWindowRect(companion.hwnd)[:2] == (
            400 + round(OFFSET[0] * companion_module._scale),
            300 + round(OFFSET[1] * companion_module._scale),
        )
        at[0] = (600, 500)
        goal = (
            600 + round(OFFSET[0] * companion_module._scale),
            500 + round(OFFSET[1] * companion_module._scale),
        )
        seen = []
        for _ in range(100):  # it glides there over a few timer ticks
            win32gui.SendMessage(
                companion.hwnd, win32con.WM_TIMER, companion_module.TIMER_ID, 0
            )
            seen.append(win32gui.GetWindowRect(companion.hwnd)[:2])
            if seen[-1] == goal:
                break
            time.sleep(0.02)
        assert seen[-1] == goal and len(seen) > 1  # arrived, and not in one jump
        companion.show("Listening")
        assert win32gui.IsWindowVisible(companion.hwnd)
        win32gui.UpdateWindow(companion.hwnd)  # paints without raising
        companion.show(None)
        assert not win32gui.IsWindowVisible(companion.hwnd)
        companion.show("")  # the resting face
        assert win32gui.IsWindowVisible(companion.hwnd)
        win32gui.UpdateWindow(companion.hwnd)
        companion.show(None)
        assert not win32gui.IsWindowVisible(companion.hwnd)
    finally:
        companion.destroy()
    assert companion.hwnd not in companion_module._windows


def test_a_failed_move_never_ends_the_session(monkeypatch):
    """Tier-1 review 12 Nov: SetWindowPos raising would leave Island.tick
    and end the app loop."""
    import win32gui

    def refuse(*args):
        raise win32gui.error(5, "SetWindowPos", "Access is denied.")

    monkeypatch.setattr(companion_module.win32gui, "SetWindowPos", refuse)
    badge = object.__new__(Companion)
    badge.cursor, badge.hwnd, badge.at, badge.pointer = (lambda: (100, 100)), 0, None, None
    badge.arrow = 1.0
    badge.text, badge.flip = "", False
    badge.follow()
    assert badge.at is None  # retried on the next timer tick
    badge.follow()  # same pointer, but the move failed: it tries again
    assert badge.at is None
    monkeypatch.setattr(companion_module.win32gui, "SetWindowPos", lambda *a: None)
    badge.follow()
    assert badge.at is not None


def test_the_resting_face_yields_to_activity():
    from ghostcursor.workspace.companion import blinking

    assert label(_app(), None) is None  # switched off
    assert label(_app(), None, idle=True) == ""  # a face, no words
    assert label(_app("Thinking"), None, idle=True) == "Thinking"
    assert label(_app(), _listener(held=[]), idle=True) == "Listening"
    assert label(_app(), None, idle=True, fullscreen=True) is None
    assert not blinking(0) and not blinking(4.84)
    assert blinking(4.85) and blinking(4.99) and not blinking(5.0)


def test_the_face_stays_beside_the_pointer_unless_switched_off(tmp_path):
    import json

    from ghostcursor import settings

    path = tmp_path / "settings.json"
    assert settings.companion_idle(path) is True  # D212
    for value in (True, False):
        path.write_text(json.dumps({"companion_idle": value}), encoding="utf-8")
        assert settings.companion_idle(path) is value


def test_two_switches_flipped_at_once_both_stick(tmp_path):
    import threading

    from ghostcursor import settings

    path = tmp_path / "settings.json"
    keys = [f"k{i}" for i in range(16)]
    threads = [threading.Thread(target=settings._set, args=(k, True, path)) for k in keys]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert all(settings.load(path).get(k) is True for k in keys)


def test_a_frame_changes_only_a_few_times_a_second():
    """The timer repaints only when the frame changes (13 Nov: 1.2% of a core
    when it repainted every 30 ms)."""

    for text, most in (("", 1), ("Thinking", 10), ("Listening", 10), (WAITING, 10), ("Done", 0)):
        frames = [beat(text, t * 0.03) for t in range(200)]  # 6 s at 30 ms
        changes = sum(a != b for a, b in zip(frames, frames[1:]))
        assert changes <= 6 * most, (text, changes)
    assert beat("", 4.9) == -1 and beat("", 0) == 0  # a blink
    # With Windows' animations off nothing moves by itself.
    assert {beat(x, t / 10, False) for x in ("Thinking", "Listening") for t in range(99)} == {3}
    assert {beat("", t / 10, False) for t in range(99)} == {0}


def test_the_timer_repaints_when_the_dot_changes_and_not_otherwise(monkeypatch):
    import time

    import win32con

    painted = []
    monkeypatch.setattr(companion_module.win32gui, "InvalidateRect", lambda h, r, e: painted.append(h))
    badge = object.__new__(Companion)
    badge.text, badge.frame, badge.started = "", None, time.monotonic()
    badge.moving, badge.flip, badge.at, badge.pointer = True, False, None, None
    badge.follow = badge.pace = lambda: None
    monkeypatch.setitem(companion_module._windows, 4242, badge)
    tick = lambda: companion_module._wnd_proc(4242, win32con.WM_TIMER, companion_module.TIMER_ID, 0)
    tick()
    assert painted == [4242]  # first frame
    tick()
    assert painted == [4242]  # same frame: no repaint
    badge.started = time.monotonic() - 4.9  # now in a blink
    tick()
    assert painted == [4242, 4242]


def test_a_badge_windows_cannot_keep_out_of_captures_never_shows():
    """EGM design review 13 Nov: if SetWindowDisplayAffinity fails the badge
    would appear in screenshots and the D179 picture, so it never shows."""
    import pytest

    def never(*a):
        raise AssertionError("a capture-visible badge was shown")

    mp = pytest.MonkeyPatch()
    mp.setattr(companion_module.win32gui, "ShowWindow", never)
    mp.setattr(companion_module.win32gui, "InvalidateRect", never)
    try:
        badge = object.__new__(Companion)
        badge.capturable, badge.text, badge.hwnd = True, None, 0
        badge.show("Thinking")
        assert badge.text is None
    finally:
        mp.undo()


def test_the_badge_renders_with_soft_edges_at_the_display_scale():
    """Real per-pixel alpha: the corners are clear, the pill is solid, and
    its curve has partly transparent pixels (anti-aliased, not stepped)."""

    for scale in (1.0, 1.25, 2.0):
        image = render("Thinking", 5, scale=scale)
        assert image.size == size_px(scale, "Thinking")
        alpha = image.getchannel("A")
        width, height = image.size
        assert alpha.getpixel((0, 0)) == 0 and alpha.getpixel((width - 1, 0)) == 0
        assert alpha.getpixel((width // 2, height // 2)) > 200  # inside the pill
        pad = round(companion_module.PAD * scale)
        edge = [alpha.getpixel((x, pad)) for x in range(height)]
        assert any(0 < a < 230 for a in edge)  # the curve is smoothed
        below = alpha.getpixel((width // 2, height - pad + round(2 * scale)))
        assert 0 < below < 140  # a soft shadow under the pill, not a hard edge
    face = render("")
    assert face.size == size_px(1.0) and face.width == face.height  # no pill
    assert face.getchannel("A").getpixel((face.width - 3, face.height // 2)) == 0


def test_every_state_has_its_own_look_and_fits():
    from ghostcursor.workspace.app import ACTIVITY_LABELS

    states = ["", "Listening", "Thinking", WAITING, "Done", "Stopped", "Could not finish"]
    assert len({render(text).tobytes() for text in states}) == len(states)
    for text in ACTIVITY_LABELS:
        assert size_px(1.0, text)[0] <= companion_module.MAX_TEXT + 70, text
    assert size_px(1.0, "Acting")[0] > size_px(1.0, "Editing")[0] + 30  # says Esc stops
    long = companion_module._words("W" * 200, 1.0)
    assert long[0].endswith("\u2026") and long[2] <= companion_module.MAX_TEXT
    # The pill opens away from the pointer: the face keeps its end of it.
    shut, wide = render("Thinking", opened=0), render("Thinking", opened=OPEN_STEPS)
    right = lambda image: image.getchannel("A").getpixel((image.width - 14, image.height // 2))
    assert right(shut) < 60 < right(wide)
    assert right(render("Thinking", opened=0, flip=True)) > 200


def test_the_face_is_next_to_the_pointer_at_the_right_edge(monkeypatch):
    """It used to jump a whole empty pill away from the pointer there."""

    monkeypatch.setattr(companion_module, "monitor_scale", lambda monitor: 1.0)
    monkeypatch.setattr(companion_module, "_scale", 1.0)
    monkeypatch.setattr(companion_module.win32gui, "SetWindowPos", lambda *a: None)
    monkeypatch.setattr(companion_module.win32api, "MonitorFromPoint", lambda *a: 1)
    monkeypatch.setattr(companion_module.win32api, "GetMonitorInfo", lambda m: {"Work": (0, 0, 1000, 800)})
    for text in ("", "Thinking"):
        badge = object.__new__(Companion)
        badge.cursor, badge.hwnd, badge.at, badge.pointer = (lambda: (990, 400)), 7, None, None
        badge.arrow, badge.text, badge.flip = 1.0, text, False
        badge.follow()
        assert badge.flip and badge.at[0] + size_px(1.0, text)[0] == 990 - OFFSET[0]
        badge.cursor = lambda: (400, 400)
        badge.follow()
        assert not badge.flip


def test_the_badge_bitmap_is_premultiplied_bgra():
    from PIL import Image

    image = Image.new("RGBA", (2, 1))
    image.putpixel((0, 0), (200, 100, 50, 255))
    image.putpixel((1, 0), (200, 100, 50, 128))
    data = companion_module._premultiplied(image)
    assert data[:4] == bytes((50, 100, 200, 255))
    assert data[4:] == bytes((25, 50, 100, 128))  # colour scaled by alpha


def test_the_badge_offset_scales_with_the_display():
    work = (0, 0, 1920, 1080)
    assert placement((100, 100), (165, 35), work, 1.25) == (
        100 + round(OFFSET[0] * 1.25),
        100 + round(OFFSET[1] * 1.25),
    )


def test_the_badge_takes_the_pointer_monitors_scaling_and_a_large_pointer(monkeypatch):
    """Dragged to a 150% monitor the badge is resized and repainted there;
    with a 2x pointer it sits twice as far off, clear of the bigger arrow."""

    moves, painted = [], []
    monkeypatch.setattr(companion_module, "_scale", 1.0)
    monkeypatch.setattr(companion_module, "monitor_scale", lambda monitor: 1.5)
    monkeypatch.setattr(companion_module.win32gui, "SetWindowPos", lambda *a: moves.append(a))
    monkeypatch.setattr(companion_module.win32gui, "InvalidateRect", lambda h, r, e: painted.append(h))
    badge = object.__new__(Companion)
    badge.cursor, badge.hwnd, badge.at, badge.pointer = (lambda: (100, 100)), 7, None, None
    badge.arrow = 2.0
    badge.text, badge.flip = "", False
    badge.follow()
    assert companion_module._scale == 1.5
    assert moves[-1][2:6] == (100 + round(OFFSET[0] * 3), 100 + round(OFFSET[1] * 3), *size_px(1.5))
    assert painted == [7]  # repainted at the new size
    badge.pointer = None  # same monitor, moved: no repaint for the scaling
    badge.follow()
    assert painted == [7]


def test_the_pointer_size_setting_is_read_and_bounded(monkeypatch):
    import winreg

    class Key:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    values = iter([(64, 4), (16, 4)])
    monkeypatch.setattr(winreg, "OpenKey", lambda *a: Key())
    monkeypatch.setattr(winreg, "QueryValueEx", lambda key, name: next(values))
    assert companion_module.pointer_scale() == 2.0
    assert companion_module.pointer_scale() == 1.0  # never smaller than standard

    def missing(*a):
        raise FileNotFoundError

    monkeypatch.setattr(winreg, "OpenKey", missing)
    assert companion_module.pointer_scale() == 1.0


def _bar(monkeypatch, wait):
    from ghostcursor.workspace import island as island_module

    now = [0.0]
    waits, pumps = [], []

    def fake_wait(seconds):
        waits.append(seconds)
        now[0] += wait(seconds)

    monkeypatch.setattr(island_module, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(island_module, "_wait", fake_wait)
    monkeypatch.setattr(island_module, "_pump_dialog", pumps.append)
    bar = object.__new__(island_module.Island)
    bar.hwnd, bar.closed, bar.hot = 7, False, None
    return bar, now, waits, pumps


def test_idle_answers_each_message_at_once_and_never_overruns(monkeypatch):
    """The bar used to sleep a whole tick when no badge showed, so a click or
    a key waited up to 0.25 s. Now it wakes per message; each wait is bounded
    by the time left (tier-1 review 13 Nov), so the main loop keeps its pace."""

    bar, now, waits, pumps = _bar(monkeypatch, lambda s: min(s, 0.07))  # a message every 70 ms
    bar.idle(0.25)
    assert now[0] == pytest.approx(0.25)
    assert pumps == [7] * 4  # handled as each one arrived
    left = 0.25
    for wait in waits:
        assert wait <= left + 1e-9
        left -= min(wait, 0.07)


def test_idle_returns_at_once_when_the_bar_closes(monkeypatch):
    from ghostcursor.workspace import island as island_module

    bar, now, waits, pumps = _bar(monkeypatch, lambda s: 0.01)

    def closing(hwnd):
        pumps.append(hwnd)
        bar.closed = True

    monkeypatch.setattr(island_module, "_pump_dialog", closing)
    bar.idle(0.25)
    assert pumps == [7] and now[0] == pytest.approx(0.01)


def test_a_lit_button_goes_dark_when_the_pointer_leaves_the_bar(monkeypatch):
    """No message says the pointer left for another window, so while a button
    is lit idle() looks every 50 ms."""

    from ghostcursor.workspace import island as island_module

    bar, now, waits, pumps = _bar(monkeypatch, lambda s: s)
    bar.hot = 99
    cleared = []
    bar.hover = lambda child: (cleared.append(child), setattr(bar, "hot", None))
    monkeypatch.setattr(island_module, "_cursor", lambda: (5, 5))
    monkeypatch.setattr(
        island_module.win32gui, "WindowFromPoint", lambda point: 99 if now[0] < 0.08 else 1
    )
    bar.idle(0.25)
    assert cleared == [None]
    # Tier-1 review 14 Nov: with a UAC prompt or the lock screen up the pointer
    # cannot be read; that must not end the app. Nor may a closing bar be lit.
    def denied():
        raise OSError(5, "GetCursorPos", "Access is denied.")

    monkeypatch.setattr(island_module, "_cursor", denied)
    bar.hot, now[0] = 99, 0.0
    bar.idle(0.1)
    assert cleared == [None, None]
    bar.hot, bar.closed = 99, True
    monkeypatch.setattr(island_module, "_pump_dialog", lambda hwnd: None)
    bar.closed = False
    monkeypatch.setattr(island_module, "_pump_dialog", lambda hwnd: setattr(bar, "closed", True))
    bar.idle(0.1)
    assert cleared == [None, None] and bar.hot == 99  # left alone while closing
    assert waits[:2] == [pytest.approx(0.05)] * 2  # short waits while lit
    assert waits[2] == pytest.approx(0.15)  # then the rest in one


def test_the_badge_glides_and_lands_exactly():
    from ghostcursor.workspace.companion import GLIDE, ease

    assert ease((0.0, 0.0), (100, 50), 0) == (0.0, 0.0)
    step = ease((0.0, 0.0), (100, 50), GLIDE)
    assert 55 < step[0] < 70 and 27 < step[1] < 35  # most of the way in one GLIDE
    spot = (0.0, 0.0)
    for _ in range(40):
        spot = ease(spot, (100, 50), 0.03)
    assert spot == (100.0, 50.0)  # exactly there, no creeping

