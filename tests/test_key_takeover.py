"""Pressing a key during Act hands control back, like moving the mouse
(Freefall, DeskDive). A low-level keyboard hook counts physical key-downs
only: injected keys (Orbyn's own typing) never count, and no key code is
kept. The count since arm() is what Takeover compares."""

from __future__ import annotations

import time

from ghostcursor.harness import act as act_mod
from ghostcursor.harness import events


def test_only_physical_key_downs_count_and_no_key_is_kept():
    watch = events.KeyWatch(install=lambda proc: [], pump=lambda stop: None)
    before = dict(vars(watch))
    watch.on_key(events.WM_KEYDOWN, 0)
    watch.on_key(events.WM_SYSKEYDOWN, 0)  # Alt combos
    watch.on_key(events.WM_KEYDOWN, events.LLKHF_INJECTED)  # Orbyn's own typing
    watch.on_key(0x0101, 0)  # key up
    assert watch.count() == 2
    changed = {k for k, v in vars(watch).items() if before.get(k) is not v}
    assert changed == {"_presses"}  # only a count: never which key


def test_a_key_pressed_after_arm_is_a_takeover_and_before_is_not():
    presses = [3]
    take = act_mod.Takeover(cursor=lambda: (5, 5), keys=lambda: presses[0])
    assert not take.moved()  # keys pressed before Orbyn started acting
    presses[0] = 4
    assert take.moved()
    take.arm()  # the person is deciding again: their typing is theirs
    assert not take.moved()


def test_without_a_key_watch_only_the_mouse_counts():
    take = act_mod.Takeover(cursor=lambda: (5, 5))
    assert not take.moved()


def test_the_watch_installs_once_and_always_unhooks():
    installed, removed = [], []
    watch = events.KeyWatch(install=lambda proc: installed.append(proc) or ["h"], uninstall=removed.append, pump=lambda stop: stop.wait(5))
    watch.start()
    for _ in range(200):
        if installed:
            break
        time.sleep(0.01)
    watch.stop()
    watch.join(2)
    assert not watch.is_alive() and len(installed) == 1 and removed == ["h"]


def test_a_failed_install_is_reported_and_ends():
    def broken(proc):
        raise OSError("no hook")

    watch = events.KeyWatch(install=broken, pump=lambda stop: None)
    watch.start()
    watch.join(2)
    assert watch.failed and not watch.is_alive()


def test_an_act_session_watches_keys_and_always_stops_the_watch(monkeypatch):
    from ghostcursor.harness.teach import Phase
    from tests.test_act_takeover import _run

    made = []

    class FakeWatch:
        failed = False

        def __init__(self, **kw):
            self.started = self.stopped = False
            made.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

        def count(self):
            return 0

    monkeypatch.setattr(events, "KeyWatch", FakeWatch)
    _run(monkeypatch, [Phase.CHOOSING, Phase.SHOWING], [(100, 100)])
    assert len(made) == 1 and made[0].started and made[0].stopped


def test_a_key_pressed_while_orbyn_acts_stops_it(monkeypatch):
    from ghostcursor.harness.teach import Phase
    from tests.test_act_takeover import _run

    presses = [0]

    class Watch:
        failed = False

        def __init__(self, **kw):
            pass

        def start(self):
            pass

        def stop(self):
            pass

        def count(self):
            return presses[0]

    monkeypatch.setattr(events, "KeyWatch", Watch)

    def typing(phase):
        if phase is Phase.CHOOSING:
            presses[0] += 1

    said, ticked, done = _run(monkeypatch, [Phase.CHOOSING, Phase.CHOOSING, Phase.SHOWING], [(100, 100)], between=typing)
    assert done == [] and any("Orbyn stopped" in s for s in said)


def test_the_key_that_approved_the_plan_is_not_a_takeover(monkeypatch):
    """arm() runs at a tick's start; the approving Enter can land after it
    and be read in the same tick. The first acting tick forgets it."""

    from ghostcursor.harness.teach import Phase
    from tests.test_act_takeover import _run

    presses = [0]

    class Watch:
        failed = False

        def __init__(self, **kw):
            pass

        start = stop = lambda self: None

        def count(self):
            return presses[0]

    monkeypatch.setattr(events, "KeyWatch", Watch)

    calls = []

    def approve(phase):  # runs after the APPROVE tick (phase has moved on)
        calls.append(phase)
        if len(calls) == 1:
            presses[0] += 1  # Enter, after that tick's arm

    said, ticked, done = _run(monkeypatch, [Phase.APPROVE, Phase.CHOOSING, Phase.SHOWING], [(100, 100)], between=approve)
    assert len(done) == 1 and not any("Orbyn stopped" in s for s in said)


def test_a_key_alone_makes_the_guarded_step_refuse(monkeypatch):
    import pytest

    from ghostcursor.harness import teach_live

    presses = [0]
    take = act_mod.Takeover(cursor=lambda: (5, 5), keys=lambda: presses[0])
    done = []
    step = teach_live._guarded(lambda s, t, took_over: done.append(s), take)

    class T:
        rect = (0, 0, 10, 10)

    presses[0] = 1
    with pytest.raises(act_mod.TookOver):
        step("x", T())
    assert done == []


def test_a_failed_key_hook_is_said_once(monkeypatch):
    from ghostcursor.harness.teach import Phase
    from tests.test_act_takeover import _run

    class Broken:
        failed = True

        def __init__(self, **kw):
            pass

        start = stop = lambda self: None

        def count(self):
            return 0

    monkeypatch.setattr(events, "KeyWatch", Broken)
    phases = [Phase.CHOOSING, Phase.SHOWING, Phase.WAITING, Phase.CHOOSING, Phase.SHOWING]  # acting twice
    said, ticked, done = _run(monkeypatch, phases, [(100, 100)])
    assert sum("Keys can't stop Orbyn" in s for s in said) == 1


def test_drive_live_stops_on_a_key_and_always_stops_the_watch(monkeypatch):
    from types import SimpleNamespace

    from ghostcursor.harness import binding, drive, teach_live
    from tests.test_act_takeover import W1

    presses, made, seen = [0], [], {}

    class Watch:
        failed = False

        def __init__(self, **kw):
            self.stopped = False
            made.append(self)

        def start(self):
            pass

        def stop(self):
            self.stopped = True

        def count(self):
            return presses[0]

    def fake_drive_until(goal, observe, choose, act, *, stop, **kw):
        seen["first"] = stop()  # arms: launch keys are the person's approval
        presses[0] += 1  # then the person presses a key
        seen["then"] = stop()
        return "result"

    monkeypatch.setattr(events, "KeyWatch", Watch)
    monkeypatch.setattr(drive, "drive_until", fake_drive_until)
    monkeypatch.setattr(binding, "bind", lambda hwnds: (W1,))
    monkeypatch.setattr(teach_live.Observer, "start", lambda self: None)
    monkeypatch.setattr(teach_live, "_escape_pressed", lambda: False)
    monkeypatch.setattr(teach_live, "_acting_banner", lambda: 0)
    monkeypatch.setattr(teach_live, "_require_physical_pixels", lambda: None)
    monkeypatch.setattr(teach_live.window, "create_overlay_window", lambda **k: "overlay")
    monkeypatch.setattr(teach_live.window, "destroy_overlay_window", lambda o: None)
    monkeypatch.setattr(act_mod, "_cursor_pos", lambda: (5, 5))
    teach_live.drive_live("g", [11], gateway=SimpleNamespace(), approved=True, say=lambda s: None)
    assert seen == {"first": False, "then": True}
    assert len(made) == 1 and made[0].stopped


def test_a_stop_before_the_pump_runs_still_ends_the_real_watch():
    """Review of 4112bcd: stop() racing run() must never leave the hook
    thread blocked in GetMessageW. Real pump, stub install."""

    for _ in range(20):
        watch = events.KeyWatch(install=lambda proc: ["h"], uninstall=lambda h: None)
        watch.start()
        started = time.monotonic()
        watch.stop()  # at once: often before run() reaches the pump
        watch.join(2)
        assert not watch.is_alive()
        assert time.monotonic() - started < 0.4  # the first WM_QUIT was not lost
