"""Event-driven change detection: Windows reports a control's state, name,
value, focus or visibility changing in a bound app, and the observer reads
again at once instead of after its 0.4 s rest. Only the bound apps' events
count; location changes (very noisy) are never hooked; the observer rests at
least MIN_READ_GAP_S between reads so an event storm cannot spin it; the hook
thread always ends."""

from __future__ import annotations

import itertools
import threading
import time

from ghostcursor.harness import events, teach_live


def test_only_meaningful_event_kinds_are_hooked_never_location():
    hooked = {e for lo, hi in events.RANGES for e in range(lo, hi + 1)}
    assert events.EVENT_OBJECT_LOCATIONCHANGE not in hooked
    for kind in (0x8002, 0x8003, 0x8005, 0x800A, 0x800C, 0x800E):  # show, hide, focus, state, name, value
        assert kind in hooked


def test_an_event_from_a_bound_app_pokes_and_others_do_not():
    pokes = []
    hook = events.ChangeHook({4242}, lambda: pokes.append(1), install=lambda *a: [])
    hook.on_event(4242)
    hook.on_event(999)  # another app on the desktop
    assert pokes == [1]


def test_the_hook_thread_installs_per_app_and_range_and_always_ends():
    installed, removed = [], []

    def install(pid, lo, hi, callback):
        installed.append((pid, lo, hi))
        return [object()]

    hook = events.ChangeHook({7, 8}, lambda: None, install=install, uninstall=removed.append, pump=lambda stop: stop.wait(5))
    hook.start()
    for _ in range(200):
        if len(installed) == 2 * len(events.RANGES):
            break
        time.sleep(0.01)
    hook.stop()
    hook.join(2)
    assert not hook.is_alive()
    assert {pid for pid, *_ in installed} == {7, 8}
    assert len(removed) == len(installed)


def test_a_failed_install_leaves_polling_working(monkeypatch):
    def broken(*a):
        raise OSError("no hooks here")

    hook = events.ChangeHook({7}, lambda: None, install=broken, pump=lambda stop: None)
    hook.start()
    hook.join(2)
    assert not hook.is_alive() and hook.failed


def test_an_event_storm_cannot_make_the_observer_read_back_to_back(monkeypatch):
    from tests.test_harness_drive import _observer_with_reads

    ok = ((0, 0, 10, 10), (), False)
    reads = []

    def counted():
        for item in itertools.repeat(ok):
            reads.append(time.monotonic())
            yield item

    observer = _observer_with_reads(monkeypatch, counted())
    monkeypatch.setattr(teach_live, "OBSERVE_INTERVAL_S", 30.0)
    observer.start()
    storm = threading.Event()

    def poke_forever():
        while not storm.is_set():
            observer.poke()
            time.sleep(0.001)  # 1000 pokes/s: a storm, without starving the GIL

    poker = threading.Thread(target=poke_forever, daemon=True)
    poker.start()
    for _ in range(300):  # up to 3 s for four reads
        if len(reads) >= 4:
            break
        time.sleep(0.01)
    storm.set()
    observer.stop()
    observer.join(2)
    gaps = [b - a for a, b in zip(reads, reads[1:])]
    assert gaps and min(gaps) >= teach_live.MIN_READ_GAP_S * 0.9


def test_a_session_hooks_its_bound_apps_and_always_unhooks(monkeypatch):
    from tests.test_act_takeover import W1, _run
    from ghostcursor.harness.teach import Phase

    made = []

    class FakeHook:
        def __init__(self, pids, poke, **kw):
            self.pids, self.poke, self.started, self.stopped = set(pids), poke, False, False
            made.append(self)

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(events, "ChangeHook", FakeHook)
    _run(monkeypatch, [Phase.CHOOSING, Phase.SHOWING], [(100, 100)])
    assert len(made) == 1 and made[0].pids == {W1.identity.pid}
    assert made[0].started and made[0].stopped


def test_pid_zero_is_never_hooked_and_no_hooks_means_no_pump():
    installed, pumped = [], []
    hook = events.ChangeHook({0}, lambda: None, install=lambda *a: installed.append(a) or [object()], pump=pumped.append)
    hook.start()
    hook.join(2)
    assert not hook.is_alive() and installed == [] and pumped == []
