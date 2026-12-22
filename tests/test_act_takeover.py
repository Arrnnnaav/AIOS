"""Moving the mouse during Act hands control back to the person (kill switch,
rule 4, beside ESC). Properties: once Orbyn is acting, a pointer move beyond
TAKEOVER_PX from where Orbyn last left it stops the session before another
step runs; while the person is reading, approving or confirming, their own
moves never count; an unreadable pointer counts as a takeover (fail safe)."""

from __future__ import annotations

import sys

import pytest

from ghostcursor.harness import Identity, bind
from ghostcursor.harness import act as act_mod
from ghostcursor.harness.teach import Phase

IDS = {11: Identity(1, "powerpnt.exe", "16")}
(W1,) = bind([11], identify_window=IDS.get, own_pid=999)


def _cursor(positions):
    """A pointer that reads each position in turn, then stays on the last."""

    seen = list(positions)
    return lambda: seen.pop(0) if len(seen) > 1 else seen[0]


def test_a_still_or_jittering_pointer_is_not_a_takeover():
    take = act_mod.Takeover(cursor=_cursor([(100, 100), (100, 100), (103, 98)]))
    assert not take.moved()
    assert not take.moved()  # a resting hand jitters a few pixels


def test_a_real_move_is_a_takeover_until_orbyn_rearms():
    pos = [(100, 100)]
    take = act_mod.Takeover(cursor=lambda: pos[0])
    pos[0] = (100 + act_mod.TAKEOVER_PX + 1, 100)
    assert take.moved()
    take.arm()  # Orbyn moved it itself (a click), or the person was deciding
    assert not take.moved()


@pytest.mark.parametrize("home, now", [(None, (1, 1)), ((1, 1), None)])
def test_an_unreadable_pointer_counts_as_a_takeover(home, now):
    reads = iter([home, now])
    take = act_mod.Takeover(cursor=lambda: next(reads))
    assert take.moved()


def _run(monkeypatch, phases, pos, *, between=None, during_act=None):
    """Run the Act loop with a fake session that moves through ``phases``,
    one per tick, with the pointer at ``pos[0]``. ``between(phase)`` runs
    while the loop sleeps (the person's hand moves then); ``during_act`` runs
    as a step is performed. Returns (status lines, phases ticked, steps done)."""

    from ghostcursor.harness import teach_live

    ticks, performed = [], []
    naps = _run.naps = []  # (phase, seconds) per loop sleep
    phase_iter = iter(phases)
    live = {}

    class _Target:
        window = W1.label
        rect = (0, 0, 10, 10)

    class _Display:
        def __init__(self, phase):
            self.phase, self.message, self.target = phase, phase.value, None

    class Session:
        completed = []
        used = []
        step = 0

        def __init__(self, goal, gateway, *, act, **kw):
            self.act = act
            self.phase = next(phase_iter)
            live["session"] = self

        def tick(self, frame, confirm=False):
            ticks.append(self.phase)
            if self.phase is Phase.SHOWING:
                self.act(object(), _Target())
            self.phase = next(phase_iter, Phase.DONE)
            return _Display(self.phase)

        def stop(self):
            pass

    def perform(*a, **k):
        performed.append(a)
        if during_act:
            during_act()
        return "clicked"

    def sleep(seconds):
        naps.append((live["session"].phase if "session" in live else None, seconds))
        if between and "session" in live:
            between(live["session"].phase)

    monkeypatch.setattr(teach_live, "bind", lambda hwnds: (W1,))
    monkeypatch.setattr(teach_live.Observer, "start", lambda self: None)
    monkeypatch.setattr(teach_live, "ModelTeachSession", Session)
    monkeypatch.setattr(teach_live, "_escape_pressed", lambda: False)
    monkeypatch.setattr(teach_live, "_acting_banner", lambda: 0)
    monkeypatch.setattr(teach_live, "_require_physical_pixels", lambda: None)
    monkeypatch.setattr(teach_live, "_audit", lambda *a: None)
    monkeypatch.setattr(teach_live.time, "sleep", sleep)
    monkeypatch.setattr(teach_live, "_live_perform", perform)
    for name, fake in {
        "create_overlay_window": lambda **k: "overlay",
        "destroy_overlay_window": lambda o: None,
        "pump_messages_nonblocking": lambda: None,
        "clear_hint": lambda o: None,
    }.items():
        monkeypatch.setattr(teach_live.window, name, fake)
    monkeypatch.setattr(act_mod, "_cursor_pos", lambda: pos[0])
    said = []
    teach_live.run_model_teach(
        "g", [11], seconds=60, gateway=object(), act=True,
        say=said.append, confirm=lambda: False,
    )  # fmt: skip
    return said, ticks, performed


def test_moving_the_mouse_while_orbyn_acts_stops_the_session(monkeypatch):
    pos = [(100, 100)]

    def grab():
        pos[0] = (400, 400)  # the person grabs the mouse during step 1

    phases = [Phase.CHOOSING, Phase.SHOWING, Phase.CHOOSING, Phase.SHOWING]
    said, ticks, performed = _run(monkeypatch, phases, pos, during_act=grab)
    assert any("moved the mouse" in s for s in said)
    assert len(performed) == 1  # no second step after the move
    assert Phase.CHOOSING not in ticks[2:]  # stopped before the next tick


def test_orbyns_own_click_is_not_a_takeover(monkeypatch):
    pos = [(100, 100)]

    def orbyn_clicks():
        pos[0] = (5, 5)  # Orbyn's click moved the pointer, not the person

    phases = [Phase.CHOOSING, Phase.SHOWING, Phase.CHOOSING, Phase.SHOWING]
    said, ticks, performed = _run(monkeypatch, phases, pos, during_act=orbyn_clicks)
    assert not any("moved the mouse" in s for s in said)
    assert len(performed) == 2


def test_the_persons_own_moves_while_deciding_never_stop_it(monkeypatch):
    pos = [(100, 100)]
    deciding = (Phase.PLANNING, Phase.APPROVE, Phase.CONFIRM_RISK, Phase.WAITING)

    def hand(phase):
        if phase in deciding:  # reading the plan, reaching for Approve/Done
            pos[0] = (pos[0][0] + 150, pos[0][1] + 40)

    phases = [
        Phase.PLANNING,
        Phase.APPROVE,
        Phase.APPROVE,
        Phase.CONFIRM_RISK,
        Phase.SHOWING,
    ]
    said, ticks, performed = _run(monkeypatch, phases, pos, between=hand)
    assert not any("moved the mouse" in s for s in said)
    assert performed  # the approved step ran


def test_a_step_is_never_performed_after_the_pointer_moved(monkeypatch):
    """The check sits right before every Act step too, not only at the top
    of the loop: a move during the model's choice stops the click."""

    from ghostcursor.harness import teach_live

    pos = [(100, 100)]
    calls = []

    def cursor():
        return pos[0]

    def live(*a, **k):
        calls.append(a)
        return "clicked"

    class _At:
        rect = (0, 0, 10, 10)

    monkeypatch.setattr(act_mod, "_cursor_pos", cursor)
    take = act_mod.Takeover()
    perform = teach_live._guarded(live, take)
    perform("step", _At())
    assert len(calls) == 1
    pos[0] = (900, 900)
    with pytest.raises(act_mod.TookOver):
        perform("step", _At())
    assert len(calls) == 1


def test_only_a_pointer_left_where_orbyn_clicked_rehomes():
    """After a step the pointer is Orbyn's only if it sits on the centre of
    the control Orbyn clicked; anywhere else the person moved it."""

    pos = [(100, 100)]
    take = act_mod.Takeover(cursor=lambda: pos[0])
    pos[0] = (55, 25)  # the centre of (10, 10, 100, 40): Orbyn clicked there
    take.placed_at((10, 10, 100, 40))
    assert not take.moved()
    pos[0] = (600, 600)  # the person moved it while the step ran
    take.placed_at((10, 10, 100, 40))
    assert take.moved()


def test_drive_stops_and_never_clicks_once_the_mouse_moved(monkeypatch):
    """drive_live (D185, approved at launch): a move stops the loop and the
    click after it is refused before it reaches act.perform."""

    from types import SimpleNamespace

    from ghostcursor.harness import drive, teach_live

    pos = [(100, 100)]
    target = SimpleNamespace(
        window=W1.label, name="Insert", control_type="TabItem", rect=(0, 0, 10, 10)
    )
    frame = SimpleNamespace(
        get=lambda cid: target, candidates=(), minimized=(), incomplete=()
    )
    clicks, seen = [], {}

    def fake_drive_until(goal, *, observe, choose, act, stop, **kw):
        observe()
        seen["still"] = stop()
        act(SimpleNamespace(id="c1"))
        seen["after_click"] = stop()
        pos[0] = (700, 300)  # the person grabs the mouse
        seen["moved"] = stop()
        with pytest.raises(PermissionError):
            act(SimpleNamespace(id="c1"))
        return "result"

    from ghostcursor.harness import binding

    monkeypatch.setattr(drive, "drive_until", fake_drive_until)
    monkeypatch.setattr(binding, "bind", lambda hwnds: (W1,))
    monkeypatch.setattr(teach_live, "bind", lambda hwnds: (W1,))
    monkeypatch.setattr(teach_live.Observer, "start", lambda self: None)
    monkeypatch.setattr(teach_live.Observer, "latest", lambda self: frame)
    pokes = []
    monkeypatch.setattr(teach_live.Observer, "poke", lambda self: pokes.append(1))
    monkeypatch.setattr(teach_live, "resolve", lambda chosen, latest: target)
    monkeypatch.setattr(teach_live, "_escape_pressed", lambda: False)
    monkeypatch.setattr(teach_live, "_acting_banner", lambda: 0)
    monkeypatch.setattr(teach_live, "_require_physical_pixels", lambda: None)

    def click(*a, **k):
        clicks.append(a)
        assert callable(k.get("took_over"))  # the check reaches act.perform
        pos[0] = (5, 5)  # Orbyn's click leaves the pointer on the target's centre
        return "clicked"

    monkeypatch.setattr(teach_live, "_live_perform", click)
    monkeypatch.setattr(
        teach_live.window, "create_overlay_window", lambda **k: "overlay"
    )
    monkeypatch.setattr(teach_live.window, "destroy_overlay_window", lambda o: None)
    monkeypatch.setattr(act_mod, "_cursor_pos", lambda: pos[0])
    assert (
        teach_live.drive_live(
            "g", [11], gateway=object(), approved=True, say=lambda s: None
        )
        == "result"
    )
    assert seen == {"still": False, "after_click": False, "moved": True}
    assert len(clicks) == 1
    assert pokes == [1]  # the drive click woke the observer too


def test_a_straight_up_or_down_move_is_a_takeover():
    pos = [(100, 100)]
    take = act_mod.Takeover(cursor=lambda: pos[0])
    pos[0] = (100, 100 + act_mod.TAKEOVER_PX + 1)
    assert take.moved()


def test_a_move_while_a_step_settles_stops_before_the_next_one(monkeypatch):
    """SHOWING after the click (Orbyn waits for the change) is still Orbyn's
    turn: the person's move then stops the session, never re-homes it."""

    pos = [(100, 100)]
    acted = []

    def hand(phase):
        if acted and phase is Phase.SHOWING:
            pos[0] = (pos[0][0] + 200, pos[0][1])

    phases = [Phase.CHOOSING, Phase.SHOWING, Phase.SHOWING, Phase.SHOWING]
    said, ticks, performed = _run(
        monkeypatch, phases, pos, between=hand, during_act=lambda: acted.append(1)
    )
    assert any("moved the mouse" in s for s in said)
    assert len(performed) == 1


def test_a_move_after_the_pre_step_check_still_stops_the_click():
    """perform can wait (a held key, the mouse-free lookup) after the loop's
    check; the move is read again right before the click or the press, so
    Orbyn's click never puts the pointer back and hides it (review of 50eb83b)."""

    from ghostcursor.providers import ExpectedChange, PlanStep
    from tests.test_harness_act import _c, _frame

    target = _frame([_c(1, "Title", "Edit", rect=(100, 200, 300, 240))]).candidates[0]
    clicks, presses = [], []
    common = dict(
        send=lambda e: None,
        click=lambda x, y: clicks.append((x, y)),
        pause=lambda s: None,
        check=lambda x, y, window: None,
        window=7,
        focus=lambda: 7,
        held=lambda: False,
        took_over=lambda: True,
    )
    step = PlanStep("s", ExpectedChange.TITLE_CHANGES, "click", "")
    with pytest.raises(act_mod.TookOver):
        act_mod.perform(step, target, **common)
    with pytest.raises(act_mod.TookOver):
        act_mod.perform(step, target, press=lambda w, t: presses.append(t) or True, **common)
    typing = PlanStep("s", ExpectedChange.TITLE_CHANGES, "type", "hi")
    with pytest.raises(act_mod.TookOver):
        act_mod.perform(typing, target, **common)
    assert clicks == [] and presses == []
    common["took_over"] = lambda: False
    assert act_mod.perform(step, target, **common) == "clicked Title"


def test_a_move_during_the_mouse_free_lookup_stops_the_fallback_click():
    from ghostcursor.providers import ExpectedChange, PlanStep
    from tests.test_harness_act import _c, _frame

    target = _frame([_c(1, "Title", "Edit", rect=(100, 200, 300, 240))]).candidates[0]
    reads, clicks = iter([False, True]), []  # still before the lookup, moved after
    with pytest.raises(act_mod.TookOver):
        act_mod.perform(
            PlanStep("s", ExpectedChange.TITLE_CHANGES, "click", ""),
            target,
            send=lambda e: None,
            click=lambda x, y: clicks.append((x, y)),
            pause=lambda s: None,
            check=lambda x, y, window: None,
            window=7,
            focus=lambda: 7,
            held=lambda: False,
            press=lambda w, t: False,  # the lookup found nothing: the mouse would do it
            took_over=lambda: next(reads),
        )
    assert clicks == []


def test_every_live_path_hands_the_takeover_check_to_perform(monkeypatch):
    """The check inside perform only works if each layer passes it on:
    _guarded -> run_model_teach's live -> _live_perform -> act.perform."""

    from ghostcursor.harness import teach_live

    take = act_mod.Takeover(cursor=lambda: (1, 1))
    seen = {}

    class _At:
        rect = (0, 0, 2, 2)

    teach_live._guarded(lambda s, t, **k: seen.update(k), take)("step", _At())
    assert seen["took_over"] == take.moved

    monkeypatch.setattr(act_mod, "perform", lambda *a, **k: seen.update(perform=k) or "ok")
    monkeypatch.setattr(teach_live, "still_bound", lambda b: True)
    from ghostcursor import audit

    monkeypatch.setattr(audit, "record", lambda *a, **k: True)  # never the real log
    check = lambda: False  # noqa: E731
    teach_live._live_perform(
        "step", _At(), 7, "notepad.exe", None, None, took_over=check
    )  # fmt: skip
    assert seen["perform"]["took_over"] is check


def test_the_act_loop_passes_the_takeover_check_down(monkeypatch):
    pos = [(100, 100)]
    phases = [Phase.CHOOSING, Phase.SHOWING]
    said, ticks, performed = _run(monkeypatch, phases, pos)
    assert performed and callable(performed[0][-1])  # took_over reaches _live_perform


def test_each_step_wakes_the_observer_to_see_its_change_sooner(monkeypatch):
    from ghostcursor.harness import teach_live

    pokes = []
    monkeypatch.setattr(teach_live.Observer, "poke", lambda self: pokes.append(1))
    said, ticks, performed = _run(monkeypatch, [Phase.CHOOSING, Phase.SHOWING], [(100, 100)])
    assert len(performed) == 1 and len(pokes) == 1


def test_restoring_a_minimized_window_with_the_mouse_is_not_a_takeover(monkeypatch):
    """Orbyn asks the person to restore a minimized window; while one is
    minimized nothing acts, so their mouse is theirs (review of 50eb83b)."""

    from types import SimpleNamespace

    from ghostcursor.harness import teach_live

    pos = [(100, 100)]
    state = {"min": ("w1",)}
    monkeypatch.setattr(teach_live.Observer, "latest", lambda self: SimpleNamespace(minimized=state["min"]))

    def hand(phase):
        if state["min"]:
            pos[0] = (pos[0][0] + 300, pos[0][1])  # to the taskbar and back
            state["min"] = ()  # restored

    phases = [Phase.CHOOSING, Phase.CHOOSING, Phase.SHOWING]
    said, ticks, performed = _run(monkeypatch, phases, pos, between=hand)
    assert not any("moved the mouse" in s for s in said)
    assert performed


def test_drive_takes_its_home_when_it_starts_not_at_launch(monkeypatch):
    """The hand settling after the person launched the drive is not a takeover."""

    from types import SimpleNamespace

    from ghostcursor.harness import binding, drive, teach_live

    pos = [(100, 100)]
    seen = {}

    def fake_drive_until(goal, *, stop, **kw):
        seen["first"] = stop()
        pos[0] = (900, 100)
        seen["then"] = stop()
        return "result"

    def launch_banner():
        return 0

    monkeypatch.setattr(drive, "drive_until", fake_drive_until)
    monkeypatch.setattr(binding, "bind", lambda hwnds: (W1,))
    monkeypatch.setattr(teach_live.Observer, "start", lambda self: None)
    monkeypatch.setattr(teach_live, "_escape_pressed", lambda: False)
    monkeypatch.setattr(teach_live, "_acting_banner", launch_banner)
    monkeypatch.setattr(teach_live, "_require_physical_pixels", lambda: None)
    monkeypatch.setattr(teach_live.window, "create_overlay_window", lambda **k: "overlay")
    monkeypatch.setattr(teach_live.window, "destroy_overlay_window", lambda o: None)
    monkeypatch.setattr(act_mod, "_cursor_pos", lambda: pos[0])

    real_takeover = act_mod.Takeover

    def takeover_then_hand_settles(*a, **k):
        made = real_takeover(*a, **k)
        pos[0] = (130, 120)  # the hand leaves the launch button
        return made

    monkeypatch.setattr(act_mod, "Takeover", takeover_then_hand_settles)
    teach_live.drive_live("g", [11], gateway=SimpleNamespace(), approved=True, say=lambda s: None)
    assert seen == {"first": False, "then": True}


def test_the_loop_ticks_faster_only_while_orbyn_has_the_mouse(monkeypatch):
    """Latency: each hand-off inside a step (the choice arriving, the act,
    the change seen) waits for a loop tick; Orbyn ticks fast while acting,
    and at the normal rate while the person reads or decides."""

    from ghostcursor.harness import teach_live

    phases = [Phase.APPROVE, Phase.APPROVE, Phase.CHOOSING, Phase.SHOWING, Phase.SHOWING]
    _run(monkeypatch, phases, [(100, 100)])
    naps = dict(_run.naps)
    assert naps[Phase.APPROVE] == teach_live.TICK_S
    assert naps[Phase.SHOWING] == teach_live.ACT_TICK_S < teach_live.TICK_S
    assert naps[Phase.CHOOSING] == teach_live.ACT_TICK_S


_CLICKS = list


def _real_session_run(monkeypatch, hand, *, step='Click "Insert"', gateway_class=None):
    """run_model_teach with the REAL ModelTeachSession (its own worker slot)
    and a real Takeover; only the screen, the clock and the click are faked.
    ``hand(phase, pos)`` moves the pointer while the loop sleeps."""

    from ghostcursor.harness import teach_live
    from ghostcursor.harness.teach import ModelTeachSession
    from ghostcursor.providers import ExpectedChange, PlanStep, TeachPlan
    from tests.test_harness_teach import FakeGateway, _c, _choice, _frame

    import dataclasses

    pos, now = [(100, 100)], [0.0]
    screen = {"frame": _frame([_c(1, state="selected=0")])}
    live, clicks = {}, _CLICKS()

    class Real(ModelTeachSession):
        def __init__(self, *a, **k):
            super().__init__(*a, clock=lambda: now[0], **k)  # the test's own time
            live["session"] = self

    def click(step, target, *a, **k):
        clicks.append(target.name)
        pos[0] = ((target.rect[0] + target.rect[2]) // 2, (target.rect[1] + target.rect[3]) // 2)
        screen["frame"] = _frame([_c(1, state="selected=1")], frame_id=2)  # the step took
        return "clicked"

    def confirm():
        session = live.get("session")
        # The person reads the plan, then presses Approve once.
        if session is None or session.phase is not Phase.APPROVE:
            return False
        asked = getattr(session, "_asked_since", None)
        return asked is not None and now[0] - asked >= session.CONFIRM_GAP_S + 0.1

    def sleep(seconds):
        now[0] += 0.1  # as a real tick, roughly
        if "session" in live:
            hand(live["session"].phase, pos)

    plan = TeachPlan((PlanStep(step, ExpectedChange.CHOSEN_STATE_CHANGES),))
    monkeypatch.setattr(teach_live, "ModelTeachSession", Real)
    monkeypatch.setattr(teach_live, "bind", lambda hwnds: (W1,))
    _real_session_run.live = live
    monkeypatch.setattr(teach_live.Observer, "start", lambda self: live.update(observer=self))
    monkeypatch.setattr(teach_live.Observer, "latest", lambda self: dataclasses.replace(screen["frame"], at=now[0]))
    monkeypatch.setattr(teach_live, "_escape_pressed", lambda: False)
    monkeypatch.setattr(teach_live, "_acting_banner", lambda: 0)
    monkeypatch.setattr(teach_live, "_require_physical_pixels", lambda: None)
    monkeypatch.setattr(teach_live, "_audit", lambda *a: None)
    monkeypatch.setattr(teach_live, "_live_perform", click)
    monkeypatch.setattr(teach_live.time, "sleep", sleep)
    for name, fake in {
        "create_overlay_window": lambda **k: "overlay",
        "destroy_overlay_window": lambda o: None,
        "pump_messages_nonblocking": lambda: None,
        "clear_hint": lambda o: None,
        "set_hint": lambda *a, **k: None,
    }.items():
        monkeypatch.setattr(teach_live.window, name, fake)
    monkeypatch.setattr(act_mod, "_cursor_pos", lambda: pos[0])
    from ghostcursor import audit

    monkeypatch.setattr(audit, "record", lambda *a, **k: True)
    said = []
    gateway = (gateway_class or FakeGateway)(plan, [_choice(_frame([_c(1)]).candidates[0].cid)])
    code = teach_live.run_model_teach(
        "g", [11], seconds=5, gateway=gateway, act=True, say=said.append, confirm=confirm
    )
    return code, said, clicks


def _while_checking(monkeypatch, do):
    """A real run whose goal check never answers; DO runs once it is asked."""
    import threading

    from tests.test_harness_teach import FakeGateway

    asked, release = threading.Event(), threading.Event()

    class SilentJev(FakeGateway):
        def judge(self, *a, **k):
            asked.set()
            release.wait(5)
            raise RuntimeError("no answer")

    phases = []

    def hand(phase, pos):
        phases.append(phase)
        if phase is Phase.CHECKING and asked.is_set():
            do(pos)

    try:
        code, said, clicks = _real_session_run(monkeypatch, hand, gateway_class=SilentJev)
    finally:
        release.set()
    assert asked.is_set() and clicks == ["Insert"]
    return code, said, phases[phases.index(Phase.CHECKING):]


def test_esc_ends_a_run_at_once_while_the_goal_check_is_unanswered(monkeypatch):
    from ghostcursor.harness import teach_live

    pressed = []

    def esc(pos):
        pressed.append(1)
        monkeypatch.setattr(teach_live, "_escape_pressed", lambda: True)

    _, said, _ = _while_checking(monkeypatch, esc)
    assert said[-1] == "Stopped - exiting." and len(pressed) == 1  # the very next tick


def test_the_time_limit_and_the_persons_mouse_while_the_goal_is_checked(monkeypatch):
    def move(pos):
        pos[0] = (pos[0][0] + 200, 300)  # nothing acts any more: their mouse is theirs

    _, said, _ = _while_checking(monkeypatch, move)
    assert not any("moved the mouse" in s for s in said)
    assert said[-1] == "Time limit reached - exiting."


def test_an_app_that_closes_after_the_last_step_is_still_a_finished_run(monkeypatch):
    def close(pos):
        _real_session_run.live["observer"].lost = "W1"

    code, said, _ = _while_checking(monkeypatch, close)
    assert code == 0 and said[-1] == "[done] all steps done"


def test_each_step_is_noted_before_it_is_done(monkeypatch):
    from ghostcursor.harness import teach_live

    order, real = [], teach_live.run_model_teach
    monkeypatch.setattr(
        teach_live, "run_model_teach", lambda *a, **k: real(*a, **k, before_act=lambda n: order.append(("note", n)))
    )

    class Clicks(list):
        def append(self, x):
            order.append(("click", x))
            super().append(x)

    monkeypatch.setattr(sys.modules[__name__], "_CLICKS", Clicks)
    _real_session_run(monkeypatch, lambda phase, pos: None)
    assert order == [("note", 1), ("click", "Insert")]


def test_real_session_reaching_for_approve_is_not_a_takeover(monkeypatch):
    def hand(phase, pos):
        if phase in (Phase.PLANNING, Phase.APPROVE):
            pos[0] = (pos[0][0] + 90, pos[0][1] + 15)  # reading, reaching for Approve

    code, said, clicks = _real_session_run(monkeypatch, hand)
    assert not any("moved the mouse" in s for s in said)
    assert clicks == ["Insert"] and code == 0


def test_real_session_grabbing_the_mouse_while_orbyn_chooses_stops_it(monkeypatch):
    """An unquoted step asks Jev; the person grabs the mouse while the
    answer is pending, and Act stops before it clicks."""

    import threading

    from tests.test_harness_teach import FakeGateway

    grabbed = threading.Event()

    class SlowJev(FakeGateway):
        def choose(self, envelope, ids, **kw):
            grabbed.wait(2)  # answers only after the hand has moved
            return super().choose(envelope, ids, **kw)

    def hand(phase, pos):
        if phase is Phase.CHOOSING:
            pos[0] = (700, 400)
            grabbed.set()

    code, said, clicks = _real_session_run(monkeypatch, hand, step="Click Insert", gateway_class=SlowJev)
    assert any("moved the mouse" in s for s in said)
    assert clicks == []
