"""Act on any application (D182): the user approves the whole plan first;
each step is performed once, at the centre of the freshly observed control;
risky controls still wait for the user; nothing acts before approval."""

from __future__ import annotations

import sys
from dataclasses import replace

import pytest

from ghostcursor.harness import act
from ghostcursor.harness.teach import ACT_SETTLE_S, ModelTeachSession, Phase
from ghostcursor.providers import ExpectedChange, PlanStep, TeachPlan
from ghostcursor.providers.schemas import parse_teach_plan
from tests.test_harness_teach import FakeGateway, SyncSlot, _c, _choice, _frame

E = ExpectedChange
#: The real scan, kept before the autouse fixture below replaces it.
REAL_HELD_INPUT = act.held_input


@pytest.fixture(autouse=True)
def _nothing_held(monkeypatch):
    """perform() waits while the real user holds a key; tests must not depend
    on this machine's keyboard."""

    monkeypatch.setattr(act, "held_input", lambda: False)


@pytest.fixture
def fake_bound(monkeypatch):
    """perform() needs a bound window; these tests use the fake handle 7 and
    count the point and the focus as on it when they name that handle."""

    monkeypatch.setattr(act, "_on_bound_window", lambda root, window: root == window)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def _session(steps, choices, plan_given=False):
    plan = TeachPlan(tuple(steps))
    done = []
    clock = Clock()
    session = ModelTeachSession(
        "fill the form",
        FakeGateway(plan, choices),
        SyncSlot(),
        clock=clock,
        plan=plan if plan_given else None,
        act=lambda step, target: done.append((step.action, target.name)) or "ok",
    )
    return session, done, clock


def test_nothing_acts_until_the_whole_plan_is_approved():
    session, done, _ = _session(
        [PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)], [_choice("c1")]
    )
    frame = _frame([_c(1)])
    shown = session.tick(frame)
    assert shown.phase is Phase.APPROVE and "Click Insert" in shown.message
    assert session.tick(frame).phase is Phase.APPROVE and done == []
    acted = session.tick(frame, confirm=True)
    assert acted.phase is Phase.SHOWING and done == [("click", "Insert")]


def test_a_reviewed_plan_still_needs_approval_to_act():
    session, done, _ = _session(
        [PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)],
        [_choice("c1")],
        plan_given=True,
    )
    assert session.tick(_frame([_c(1)])).phase is Phase.APPROVE and done == []


def test_each_step_acts_once_then_completes_on_change_or_settle():
    session, done, clock = _session(
        [
            PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES),
            PlanStep("Type the title", E.CHOSEN_STATE_CHANGES, "type", "Q3"),
        ],
        [_choice("c1"), _choice("c2")],
    )
    title = _c(2, "Title", "Edit", rect=(10, 100, 200, 130))
    session.tick(_frame([_c(1, state="selected=0"), title]))
    session.tick(_frame([_c(1, state="selected=0"), title]), confirm=True)
    session.tick(_frame([_c(1, state="selected=0"), title]))  # no second click
    assert done == [("click", "Insert")]
    session.tick(_frame([_c(1, state="selected=1"), title], frame_id=2))
    assert session.completed[0] == (1, "observed chosen_state_changes")
    assert done[-1] == ("type", "Title")
    clock.now = ACT_SETTLE_S
    result = session.tick(_frame([_c(2, "Title", "Edit")], frame_id=4))
    assert result.phase is Phase.DONE
    assert session.completed[1] == (2, "acted (no change seen)")
    # The end says which step to check; step 1 was seen, so it is not named.
    assert result.message == "all steps done, but no change was seen after step 2: check it"


def test_a_risky_control_waits_for_the_user_before_acting():
    session, done, _ = _session(
        [PlanStep("Delete the slide", E.CHOSEN_DISAPPEARS)], [_choice("c1")]
    )
    frame = _frame([_c(1, "Delete Slide", "Button")])
    session.tick(frame)
    session.tick(frame, confirm=True)  # approves the plan
    assert session.tick(frame).phase is Phase.CONFIRM_RISK and done == []
    session.tick(frame, confirm=True)
    assert done == [("click", "Delete Slide")]


def test_a_failed_action_blocks_instead_of_retrying_blind():
    plan = TeachPlan((PlanStep("Press", E.TITLE_CHANGES, "keys", "esc"),))
    session = ModelTeachSession(
        "x",
        FakeGateway(plan, [_choice("c1")]),
        SyncSlot(),
        clock=lambda: 0.0,
        plan=plan,
        act=lambda step, target: act.perform(
            step,
            target,
            send=lambda e: None,
            click=lambda x, y: None,
            check=lambda x, y, window: None, window=7, focus=lambda: 7),
    )
    frame = _frame([_c(1)])
    session.tick(frame, confirm=True)
    assert session.tick(frame).phase is Phase.BLOCKED


@pytest.mark.usefixtures("fake_bound")
def test_perform_clicks_the_observed_centre_then_sends_the_action():
    clicks, sent = [], []
    target = _frame([_c(1, "Title", "Edit", rect=(100, 200, 300, 240))]).candidates[0]

    def run(action, text=""):
        clicks.clear(), sent.clear()
        return act.perform(
            PlanStep("s", E.TITLE_CHANGES, action, text),
            target,
            send=sent.append,
            click=lambda x, y: clicks.append((x, y)),
            pause=lambda s: None,
            check=lambda x, y, window: None, window=7, focus=lambda: 7)

    assert run("click") == "clicked Title" and clicks == [(200, 220)] and not sent
    run("type", "hi\n")
    assert len(sent[0]) == 6  # h, i, enter: down+up each
    run("paste")
    assert [e.u.ki.wVk for e in sent[0]] == [0x11, 0x56, 0x56, 0x11]
    run("keys", "ctrl+shift+s")
    assert [e.u.ki.wVk for e in sent[0]][:3] == [0x11, 0x10, 0x53]
    assert run("none") == "nothing to do" and not clicks


@pytest.mark.parametrize("chord", ["", "ctrl+banana", "ctrl++", "ctrl+ ", "+s"])
def test_bad_key_chords_are_refused(chord):
    with pytest.raises(ValueError):
        act.chord_events(chord)


# The stop key is refused by chord_events' OWN guard, not incidentally by an
# unknown-key lookup -- so assert the guard's message fires, and in any case
# (an uppercase ESC must not slip past casefold). This is the model being
# unable to synthesize the user's stop key (D020).
@pytest.mark.parametrize(
    "chord",
    ["esc", "ESC", "escape", "ESCAPE", "ctrl+escape", "Ctrl+Escape", "shift+ESC"],
)
def test_the_stop_key_is_refused_by_the_guard_in_any_case(chord):
    with pytest.raises(ValueError, match="refused key chord"):
        act.chord_events(chord)


# The Windows key and Alt+Tab leave the approved window (shell, Run dialog,
# lock screen, another app); a model-written plan must not reach them.
@pytest.mark.parametrize(
    "chord",
    [
        "win", "WIN+r", "win+d", "alt+tab", "Alt+Shift+Tab",
        # other whitespace must not slip a name past the guard (review of d0f3e5a)
        "win\t", "\twin+r", "win\u00a0", "alt\t+tab", "alt+tab\n", "esc\t",
    ],
)  # fmt: skip
def test_keys_that_leave_the_approved_window_are_refused(chord):
    with pytest.raises(ValueError, match="refused key chord"):
        act.chord_events(chord)


@pytest.mark.parametrize("key", ["\u00aa", "\u00b3", "\u00e9"])
def test_a_non_ascii_letter_is_not_a_key(key):
    # isalnum() is true for these, and ord() would be a browser/media key.
    with pytest.raises(ValueError):
        act.vk_of(key)


def test_ordinary_shortcuts_still_pass():
    assert len(act.chord_events("ctrl+shift+s")) == 6
    assert len(act.chord_events("alt+f")) == 4
    assert len(act.chord_events("tab")) == 2


def test_plans_carry_an_action_and_old_plans_default_to_click():
    old = parse_teach_plan(
        '{"steps":[{"instruction":"Click Insert","expected_change":"title_changes"}]}'
    )
    assert old.steps[0].action == "click" and old.steps[0].text == ""
    new = parse_teach_plan(
        '{"steps":[{"instruction":"Type","expected_change":"title_changes",'
        '"action":"type","text":"Q3 deck"}]}'
    )
    assert (new.steps[0].action, new.steps[0].text) == ("type", "Q3 deck")
    with pytest.raises(Exception):
        parse_teach_plan(
            '{"steps":[{"instruction":"x","expected_change":"title_changes",'
            '"action":"format_disk","text":""}]}'
        )


def test_a_blocked_desktop_or_elevated_window_gets_no_input():
    target = _frame([_c(1)]).candidates[0]
    clicks = []
    with pytest.raises(PermissionError, match="administrator"):
        act.perform(
            PlanStep("s", E.TITLE_CHANGES),
            target,
            click=lambda x, y: clicks.append((x, y)),
            check=lambda x, y, window: "that window runs as administrator", window=7, focus=lambda: 7)
    assert clicks == []


def test_this_process_can_ask_its_own_elevation():
    assert act._elevated() in (True, False)


def test_a_denied_control_is_never_acted_on_even_if_jev_picks_it():
    session, done, _ = _session(
        [PlanStep("Remove the row", E.CHOSEN_DISAPPEARS)], [_choice("c1")]
    )
    session.deny = ("delete",)
    frame = _frame([_c(1, "Delete row", "Button")])
    session.tick(frame)
    session.tick(frame, confirm=True)  # approve plan
    out = session.tick(frame, confirm=True)  # past risk gate
    assert out.phase is Phase.BLOCKED and "not to touch" in out.message
    assert done == []


def test_an_empty_deny_entry_blocks_nothing():
    session, done, _ = _session(
        [PlanStep("Click it", E.CHOSEN_STATE_CHANGES)], [_choice("c1")]
    )
    session.deny = ("",)  # must not match every control
    frame = _frame([_c(1, "Save", "Button")])
    session.tick(frame)
    session.tick(frame, confirm=True)
    assert done == [("click", "Save")]


def test_act_audit_writes_a_screen_text_free_line(tmp_path, monkeypatch):
    import json

    from ghostcursor.harness import teach_live

    from ghostcursor import audit

    class B:
        class identity:
            executable = "powerpnt.exe"

    teach_live._audit(
        [B()], [(1, "observed chosen_state_changes"), (2, "you confirmed")], 0
    )
    audit.flush()  # D187: the run line now lives in the one audit log
    line = json.loads(audit.default_path().read_text(encoding="utf-8").splitlines()[-1])
    assert line["app"] == "powerpnt.exe" and line["code"] == "0"
    assert line["completed"] == 2 and line["event"] == "act_run"
    assert "goal" not in line and "name" not in json.dumps(line)


def test_step_verification_stops_on_a_confident_no(monkeypatch):
    """In Act, a settle with no observed change asks Jev; on a confident 'no'
    the person looks: no click is ever made twice (D209)."""
    from ghostcursor.providers.schemas import Choice

    session, done, clock = _session(
        [PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)], [_choice("c1")]
    )
    session.gateway.judge = lambda env, qs, **k: {
        "happened": Choice("no", {"no": 0.95, "yes": 0.05})
    }
    frame = lambda fid=1: _frame([_c(1, state="selected=0")], frame_id=fid)
    session.tick(frame())  # APPROVE
    session.tick(frame(), confirm=True)  # approve -> act
    assert done == [("click", "Insert")]
    clock.now = ACT_SETTLE_S
    out = session.tick(frame(fid=2))  # settle, no change: Jev says no
    assert out.phase is Phase.BLOCKED and session.completed == [] and len(done) == 1
    assert "may not have taken effect" in out.message


def test_step_verification_lets_the_step_stand_when_jev_is_unsure(monkeypatch):
    from ghostcursor.providers.schemas import Choice

    session, done, clock = _session(
        [PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)], [_choice("c1")]
    )
    session.gateway.judge = lambda env, qs, **k: {
        "happened": Choice("unsure", {"unsure": 0.9})
    }
    frame = lambda fid=1: _frame([_c(1, state="selected=0")], frame_id=fid)
    session.tick(frame())
    session.tick(frame(), confirm=True)
    clock.now = ACT_SETTLE_S
    session.tick(frame(fid=2))
    assert session.completed == [(1, "acted (no change seen)")]  # fail-open, and said


def _checked(answer, *, frame_at=10.0, **frame_kw):
    """One seen step, then the goal check. ANSWER: a Choice or an error."""
    import dataclasses

    session, done, clock = _session([PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)], [_choice("c1")])
    asked = []

    def judge(envelope, questions, **kw):
        asked.append((envelope, questions))
        if isinstance(answer, BaseException):
            raise answer
        return {"reached": answer}

    session.gateway.judge = judge
    session.tick(_frame([_c(1, state="selected=0")]))
    session.tick(_frame([_c(1, state="selected=0")]), confirm=True)
    after = _frame([_c(1, state="selected=1")], frame_id=2)
    first = session.tick(after)
    assert first.phase is Phase.CHECKING and asked == []  # the screen settles first
    clock.now = ACT_SETTLE_S - 0.5
    soon = session.tick(dataclasses.replace(after, at=clock.now))
    assert soon.phase is Phase.CHECKING and asked == []  # fresh, but still settling
    clock.now = ACT_SETTLE_S + 1
    old = session.tick(dataclasses.replace(after, at=0.0))
    assert old.phase is Phase.CHECKING and asked == []  # a look from before proves nothing
    out = session.tick(dataclasses.replace(after, at=frame_at, **frame_kw))
    return session, out, asked, done


@pytest.mark.parametrize(
    "choice, sure, says",
    [
        ("yes", 0.95, "the result looks right"),
        ("no", 0.95, "the goal may not be reached, check it"),
        ("yes", 0.6, "Orbyn could not tell if the goal was reached"),
        ("no", 0.6, "Orbyn could not tell if the goal was reached"),
        ("unsure", 0.99, "Orbyn could not tell if the goal was reached"),
    ],
)
def test_after_the_last_step_the_result_is_checked_and_only_told(choice, sure, says):
    from ghostcursor.providers.schemas import Choice

    session, out, asked, done = _checked(Choice(choice, {choice: sure}))
    assert out.phase is Phase.DONE and out.message == f"all steps done; {says}"
    assert session.goal_check == says
    assert done == [("click", "Insert")]  # whatever it says, nothing more is done
    envelope = asked[0][0]
    assert "goal" in envelope.trusted and "steps" in envelope.tainted  # screen text stays data


def test_a_screen_too_big_to_ask_about_still_ends_the_run(monkeypatch):
    from ghostcursor.providers.schemas import Choice

    def too_big(self, frame):
        raise ValueError("too many items")

    monkeypatch.setattr(ModelTeachSession, "_ask_goal", too_big)
    session, out, _, _ = _checked(Choice("yes", {"yes": 1.0}))
    assert out.phase is Phase.DONE and out.message == "all steps done"


def test_no_answer_claims_nothing_about_the_goal():
    session, out, _, _ = _checked(RuntimeError("Jev is down"))
    assert out.phase is Phase.DONE and out.message == "all steps done" and session.goal_check == ""


def test_a_window_not_fully_read_is_never_judged_and_never_holds_the_end():
    import dataclasses

    from ghostcursor.harness.teach import CHECK_WAIT_S
    from ghostcursor.providers.schemas import Choice

    session, out, asked, _ = _checked(Choice("yes", {"yes": 1.0}), incomplete=("W1",))
    assert out.phase is Phase.CHECKING and asked == []
    session.clock.now = CHECK_WAIT_S + 1
    out = session.tick(dataclasses.replace(_frame([_c(1)], frame_id=3), at=0.0))
    assert out.phase is Phase.DONE and out.message == "all steps done" and asked == []


def test_a_run_whose_every_step_was_seen_just_says_done():
    session, _, _ = _session([PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)], [_choice("c1")])
    session.tick(_frame([_c(1, state="selected=0")]))
    session.tick(_frame([_c(1, state="selected=0")]), confirm=True)
    result = session.tick(_frame([_c(1, state="selected=1")], frame_id=2))
    assert result.phase is Phase.DONE and result.message == "all steps done"


@pytest.mark.usefixtures("fake_bound")
def test_paste_text_carries_known_text_then_restores_the_clipboard():
    """Cross-app context carry (D182 activation): paste_text puts Orbyn's text
    on the clipboard, focuses the observed control, pastes with ctrl+v, then
    restores the user's prior clipboard so Orbyn's text is never left behind."""

    target = _frame([_c(1, "Body", "Edit", rect=(100, 200, 300, 240))]).candidates[0]
    clicks, sent, clip_writes = [], [], []

    out = act.perform(
        PlanStep(
            "Paste the address", E.CHOSEN_STATE_CHANGES, "paste_text", "221B Baker St"
        ),
        target,
        send=sent.append,
        click=lambda x, y: clicks.append((x, y)),
        pause=lambda s: None,
        check=lambda x, y, window: None,
        get_clip=lambda: "USER PRIOR",
        set_clip=clip_writes.append,
        later=lambda job: job(), window=7, focus=lambda: 7)
    assert out == "pasted 13 characters"
    assert clicks == [(200, 220)]  # focused the observed control first
    assert [e.u.ki.wVk for e in sent[0]] == [0x11, 0x56, 0x56, 0x11]  # ctrl+v
    # set to our text, then restored to the user's prior clipboard (never left ours)
    assert clip_writes == ["221B Baker St", "USER PRIOR"]


@pytest.mark.usefixtures("fake_bound")
def test_paste_text_restores_the_clipboard_even_if_the_paste_fails():
    """The guard (D018 mutation target): the restore is in a finally, so a
    failed paste still puts the user's clipboard back -- Orbyn's text is never
    stranded on the clipboard."""

    target = _frame([_c(1, "Body", "Edit", rect=(10, 10, 50, 50))]).candidates[0]
    clip_writes = []

    def boom(_events):
        raise OSError("SendInput failed")

    with pytest.raises(OSError, match="SendInput failed"):
        act.perform(
            PlanStep("Paste", E.CHOSEN_STATE_CHANGES, "paste_text", "secret-carry"),
            target,
            send=boom,
            click=lambda x, y: None,
            pause=lambda s: None,
            check=lambda x, y, window: None,
            get_clip=lambda: "USER PRIOR",
            set_clip=clip_writes.append,
            later=lambda job: job(), window=7, focus=lambda: 7)
    assert clip_writes[-1] == "USER PRIOR"  # restored despite the failure
    assert "secret-carry" not in clip_writes[-1:]  # ours is not what's left


@pytest.mark.usefixtures("fake_bound")
def test_paste_text_with_no_text_touches_nothing():
    target = _frame([_c(1, "Body", "Edit")]).candidates[0]
    clip_writes, clicks = [], []
    out = act.perform(
        PlanStep("Paste", E.CHOSEN_STATE_CHANGES, "paste_text", ""),
        target,
        send=lambda e: None,
        click=lambda x, y: clicks.append(1),
        pause=lambda s: None,
        check=lambda x, y, window: None,
        get_clip=lambda: "USER PRIOR",
        set_clip=clip_writes.append,
        later=lambda job: job(), window=7, focus=lambda: 7)
    assert out == "nothing to paste" and clip_writes == []


def test_paste_text_is_refused_on_a_blocked_or_elevated_window():
    """The lock/admin blocker runs before any clipboard write or paste."""

    target = _frame([_c(1, "Body", "Edit")]).candidates[0]
    clip_writes = []
    with pytest.raises(PermissionError, match="administrator"):
        act.perform(
            PlanStep("Paste", E.CHOSEN_STATE_CHANGES, "paste_text", "x"),
            target,
            send=lambda e: None,
            click=lambda x, y: None,
            pause=lambda s: None,
            check=lambda x, y, window: "that window runs as administrator",
            get_clip=lambda: "PRIOR",
            set_clip=clip_writes.append,
            later=lambda job: job(), window=7, focus=lambda: 7)
    assert clip_writes == []  # nothing written to the clipboard


@pytest.mark.usefixtures("fake_bound")
def test_paste_text_restore_failure_does_not_mask_the_real_error():
    """Tier-1 review followup: if restoring the clipboard itself fails, that
    must not propagate or hide the paste's own error."""

    target = _frame([_c(1, "Body", "Edit")]).candidates[0]
    calls = {"n": 0}

    def flaky_set(_text):
        calls["n"] += 1
        if calls["n"] == 2:  # the restore call
            raise OSError("clipboard locked at restore")

    # paste fails; restore also fails -> the ORIGINAL paste error surfaces
    with pytest.raises(OSError, match="SendInput failed"):
        act.perform(
            PlanStep("Paste", E.CHOSEN_STATE_CHANGES, "paste_text", "x"),
            target,
            send=lambda e: (_ for _ in ()).throw(OSError("SendInput failed")),
            click=lambda x, y: None,
            pause=lambda s: None,
            check=lambda x, y, window: None,
            get_clip=lambda: "PRIOR",
            set_clip=flaky_set,
            later=lambda job: job(), window=7, focus=lambda: 7)
    # happy paste, restore fails -> still returns cleanly (error swallowed)
    calls["n"] = 0
    out = act.perform(
        PlanStep("Paste", E.CHOSEN_STATE_CHANGES, "paste_text", "hi"),
        target,
        send=lambda e: None,
        click=lambda x, y: None,
        pause=lambda s: None,
        check=lambda x, y, window: None,
        get_clip=lambda: "PRIOR",
        set_clip=flaky_set,
        later=lambda job: job(), window=7, focus=lambda: 7)
    assert out == "pasted 2 characters"


class _Desk:
    """user32 for blocker(): default desktop, window ``hit`` at every point,
    every window top-level and in one process; ``owners``, ``classes`` and
    ``threads`` describe the windows."""

    def __init__(self, hit, owners=(), classes=(), threads=()):
        self.hit, self.owners = hit, dict(owners)
        self.classes, self.threads = dict(classes), dict(threads)

    def OpenInputDesktop(self, *_):
        return 1

    def GetUserObjectInformationW(self, _desktop, _index, name, *_):
        name.value = "Default"

    def CloseDesktop(self, _):
        pass

    def WindowFromPoint(self, _point):
        return self.hit

    def GetAncestor(self, hwnd, _flag):
        return hwnd

    def GetWindow(self, hwnd, _flag):
        return self.owners.get(hwnd, 0)

    def GetClassNameW(self, hwnd, name, _size):
        name.value = self.classes.get(hwnd, "")

    def GetWindowThreadProcessId(self, hwnd, pid):
        if pid is not None:
            pid._obj.value = 100
        return self.threads.get(hwnd, 1)


@pytest.mark.parametrize(
    "desk, refused",
    [
        (_Desk(hit=9), False),  # the bound window itself
        (_Desk(hit=7, owners={7: 9}), False),  # its own dialog
        (_Desk(hit=7, owners={7: 8, 8: 9}), False),  # a dialog of its dialog
        (_Desk(hit=7, classes={7: "#32768"}), False),  # its menu, same thread
        (_Desk(hit=7, classes={7: "#32768"}, threads={7: 2}), True),  # other thread
        (_Desk(hit=7), True),  # another window of the same app on top
        (_Desk(hit=7, owners={7: 7}), True),  # an owner cycle ends, refused
        (_Desk(hit=0), True),  # off screen
    ],
)
def test_only_the_bound_window_its_dialogs_and_menus_take_input(monkeypatch, desk, refused):
    monkeypatch.setattr(act, "_elevated", lambda pid=None: False)
    monkeypatch.setattr(act, "_user32", desk)
    reason = act.blocker(5, 5, window=9)
    assert (reason is not None and "covered" in reason) if refused else reason is None


def test_without_a_bound_window_only_the_lock_and_admin_checks_run(monkeypatch):
    monkeypatch.setattr(act, "_elevated", lambda pid=None: False)
    monkeypatch.setattr(act, "_user32", _Desk(hit=7))
    assert act.blocker(5, 5) is None


def test_perform_hands_the_bound_window_to_the_blocker():
    seen = []
    target = _c("c1", "Bold", "Button")
    act.perform(
        PlanStep("s", E.TITLE_CHANGES, action="click"),
        target,
        window=9,
        click=lambda x, y: None,
        check=lambda x, y, window: seen.append(window),
    )
    assert seen == [9]


def test_the_live_act_path_passes_the_bound_window(monkeypatch):
    from ghostcursor.harness import teach_live

    seen = []
    monkeypatch.setattr(act, "perform", lambda step, target, window, press=None, took_over=None: seen.append(window))
    teach_live._live_perform(None, None, 9)
    assert seen == [9]


def test_keys_are_not_sent_when_focus_moved_to_another_window(monkeypatch):
    monkeypatch.setattr(act, "_user32", _Desk(hit=9))
    sent = []
    with pytest.raises(PermissionError, match="focus moved"):
        act.perform(
            PlanStep("s", E.TITLE_CHANGES, action="type", text="secret"),
            _c("c1", "Title", "Edit"),
            window=9,
            focus=lambda: 7,  # a toast took focus after the click
            pause=lambda s: None,
            click=lambda x, y: None,
            send=sent.append,
            check=lambda x, y, window: None,
        )
    assert sent == []
    act.perform(
        PlanStep("s", E.TITLE_CHANGES, action="type", text="ok"),
        _c("c1", "Title", "Edit"),
        window=9,
        focus=lambda: 9,
        pause=lambda s: None,
        click=lambda x, y: None,
        send=sent.append,
        check=lambda x, y, window: None,
    )
    assert len(sent) == 1


def test_act_waits_for_a_held_key_to_be_released():
    held = iter([True, True, False])
    pauses = []
    act.wait_for_release(lambda: next(held), pauses.append)
    assert pauses == [0.05, 0.05]


def test_act_gives_up_inside_the_stop_budget_while_a_key_stays_held():
    pauses = []
    with pytest.raises(act.UserBusy, match="holding a key"):
        act.wait_for_release(lambda: True, pauses.append)
    assert sum(pauses) <= act.MAX_HELD_WAIT_S < 0.5  # D020: Stop within 0.5 s


def test_a_held_key_means_nothing_is_clicked_or_sent():
    clicks, sent = [], []
    with pytest.raises(act.UserBusy):
        act.perform(
            PlanStep("s", E.TITLE_CHANGES, action="type", text="hi"),
            _c("c1", "Title", "Edit"),
            held=lambda: True,
            pause=lambda s: None,
            click=lambda x, y: clicks.append((x, y)),
            send=sent.append,
            check=lambda x, y, window: None, window=7, focus=lambda: 7)
    assert clicks == [] and sent == []


def test_a_busy_user_makes_teach_wait_a_tick_instead_of_blocking():
    plan = TeachPlan((PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES),))
    busy = [True]
    done = []

    def perform(step, target):
        if busy[0]:
            raise act.UserBusy("you are holding a key or mouse button, so Orbyn is waiting")
        done.append(target.name)
        return "clicked"

    session = ModelTeachSession(
        "x", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=lambda: 0.0, plan=plan, act=perform
    )
    frame = _frame([_c(1)])
    session.tick(frame)  # the plan is shown
    shown = session.tick(frame, confirm=True)
    assert shown.phase is Phase.SHOWING and "waiting" in shown.message and done == []
    busy[0] = False
    session.tick(frame)
    assert done == ["Insert"]


@pytest.mark.parametrize("chord", ["win+r", "alt+tab", "ctrl+bogus", "", "esc"])
def test_a_plan_with_a_chord_that_cannot_be_sent_stops_before_approval(chord):
    # FOLLOWUPS (review of 8f8e092): a bad chord stopped the run after approval.
    plan = TeachPlan((
        PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES),
        PlanStep("Press the keys", E.CHOSEN_STATE_CHANGES, action="keys", text=chord),
    ))
    done = []
    session = ModelTeachSession(
        "x", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=lambda: 0.0, plan=plan,
        act=lambda step, target: done.append(target.name) or "ok",
    )
    shown = session.tick(_frame([_c(1)]), confirm=True)
    assert shown.phase is Phase.BLOCKED and "step 2" in shown.message and done == []


def test_a_key_that_stays_held_ends_the_session_with_a_reason():
    # FOLLOWUPS (review of 436d779): the retry had no cap.
    from ghostcursor.harness.teach import MAX_BUSY_TICKS

    plan = TeachPlan((PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES),))

    def perform(step, target):
        raise act.UserBusy("you are holding a key or mouse button, so Orbyn is waiting")

    session = ModelTeachSession(
        "x", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=lambda: 0.0, plan=plan, act=perform
    )
    frame = _frame([_c(1)])
    session.tick(frame)  # the plan is shown
    session.tick(frame, confirm=True)  # approve; the first try waits
    for _ in range(MAX_BUSY_TICKS - 1):
        assert session.tick(frame).phase is Phase.SHOWING
    shown = session.tick(frame)
    assert shown.phase is Phase.BLOCKED and "held down" in shown.message


def test_the_held_key_count_starts_again_after_a_step_is_done():
    from ghostcursor.harness.teach import MAX_BUSY_TICKS

    busy = [MAX_BUSY_TICKS - 1]
    done = []

    def perform(step, target):
        if busy[0]:
            busy[0] -= 1
            raise act.UserBusy("you are holding a key or mouse button, so Orbyn is waiting")
        busy[0] = MAX_BUSY_TICKS - 1  # the next step waits as long again
        done.append(target.name)
        return "ok"

    plan = TeachPlan((
        PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES),
        PlanStep("Click Insert again", E.CHOSEN_STATE_CHANGES),
    ))
    clock = Clock()
    session = ModelTeachSession(
        "x", FakeGateway(plan, [_choice("c1"), _choice("c1")]), SyncSlot(), clock=clock, plan=plan, act=perform
    )
    frame = _frame([_c(1)])
    session.tick(frame)  # the plan is shown
    session.tick(frame, confirm=True)
    for _ in range(MAX_BUSY_TICKS):
        session.tick(frame)
    assert done == ["Insert"]
    clock.now = ACT_SETTLE_S  # step 1 settles; step 2 starts
    for n in range(2 * MAX_BUSY_TICKS):
        shown = session.tick(_frame([_c(1)], frame_id=2 + n))
        assert shown.phase is not Phase.BLOCKED, shown.message
        if len(done) == 2:
            break
    assert done == ["Insert", "Insert"]


def test_every_event_orbyn_sends_carries_its_signature():
    events = act.text_events("a") + act.chord_events("ctrl+s")
    assert {e.u.ki.dwExtraInfo for e in events} == {act.INPUT_SIGNATURE}
    sent = []
    original = act._send
    try:
        act._send = sent.extend
        act.click_at(10, 10)
    finally:
        act._send = original
    assert {e.u.mi.dwExtraInfo for e in sent} == {act.INPUT_SIGNATURE}


def test_the_held_key_scan_never_reads_escape(monkeypatch):
    read = []

    class Keys:
        def GetAsyncKeyState(self, vk):
            read.append(vk)
            return 0

    monkeypatch.setattr(act, "_user32", Keys())
    assert REAL_HELD_INPUT() is False
    assert 0x1B not in read and {0x01, 0x10, 0x41} <= set(read)


@pytest.mark.usefixtures("fake_bound")
def test_a_whole_step_with_a_held_key_stays_inside_the_stop_budget():
    pauses, calls = [], [0]

    def held():  # held through every poll, let go at the final check: the worst case
        calls[0] += 1
        return calls[0] <= round(act.MAX_HELD_WAIT_S / 0.05)

    act.perform(
        PlanStep("s", E.TITLE_CHANGES, action="paste_text", text="hello"),
        _c("c1", "Title", "Edit"),
        held=held,
        pause=pauses.append,
        click=lambda x, y: None,
        send=lambda e: None,
        check=lambda x, y, window: None,
        set_clip=lambda t: None,
        get_clip=lambda: None, window=7, focus=lambda: 7,
        later=lambda job: None)  # the restore runs off the step: not in its budget
    assert sum(pauses) < 0.5  # D020: Stop reaches a running Act within 0.5 s


def test_a_key_name_with_a_space_inside_still_works():
    assert [e.u.ki.wVk for e in act.chord_events("ctrl+page down")] == [0x11, 0x22, 0x22, 0x11]


def test_an_emoji_is_typed_as_its_surrogate_pair():
    events = act.text_events("a\U0001F600")
    assert [e.u.ki.wScan for e in events] == [0x61, 0x61, 0xD83D, 0xD83D, 0xDE00, 0xDE00]


def test_a_confident_no_after_typing_blocks_instead_of_typing_again():
    from ghostcursor.providers.schemas import Choice

    session, done, clock = _session(
        [PlanStep("Type the title", E.TITLE_CHANGES, action="type", text="Q3")],
        [_choice("c1"), _choice("c1")],
    )
    session.gateway.judge = lambda env, qs, **k: {
        "happened": Choice("no", {"no": 0.95, "yes": 0.05})
    }
    frame = lambda fid=1: _frame([_c(1, state="selected=0")], frame_id=fid)
    session.tick(frame())
    session.tick(frame(), confirm=True)
    clock.now = ACT_SETTLE_S
    out = session.tick(frame(fid=2))
    assert out.phase is Phase.BLOCKED and len(done) == 1


def test_step_verification_never_runs_on_the_ui_tick():
    """The verify call goes to the worker slot; a slot that has not answered
    yet leaves the tick free to return (and the loop free to read ESC)."""
    from ghostcursor.providers.schemas import Choice

    session, done, clock = _session(
        [PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)], [_choice("c1")]
    )
    session.gateway.judge = lambda env, qs, **k: {"happened": Choice("no", {"no": 0.95})}
    frame = lambda fid=1: _frame([_c(1, state="selected=0")], frame_id=fid)
    session.tick(frame())
    session.tick(frame(), confirm=True)
    submitted = []
    session.slot.submit = lambda work: submitted.append(work) or 99
    session.slot.poll = lambda rid: None
    clock.now = ACT_SETTLE_S
    out = session.tick(frame(fid=2))
    assert len(submitted) == 1 and out.phase is Phase.SHOWING and session.completed == []



def _paste(target, **kw):
    values = dict(
        send=lambda e: None,
        click=lambda x, y: None,
        pause=lambda s: None,
        check=lambda x, y, window: None,
        clip_seq=lambda: 1,
        window=7,
        focus=lambda: 7,
    )
    values.update(kw)
    return act.perform(
        PlanStep("Paste", E.CHOSEN_STATE_CHANGES, "paste_text", "ours"), target, **values
    )


@pytest.mark.usefixtures("fake_bound")
def test_paste_text_restores_after_the_step_returns():
    """The 0.2 s wait and the restore run off the step, so Stop is read again
    within D020's 0.5 s; the restore still happens."""

    target = _frame([_c(1, "Body", "Edit")]).candidates[0]
    clip_writes, jobs = [], []
    out = _paste(
        target, get_clip=lambda: "PRIOR", set_clip=clip_writes.append, later=jobs.append
    )
    assert out == "pasted 4 characters" and clip_writes == ["ours"] and len(jobs) == 1
    jobs[0]()
    assert clip_writes == ["ours", "PRIOR"]


@pytest.mark.usefixtures("fake_bound")
def test_a_copy_made_during_the_paste_wait_is_kept():
    # FOLLOWUPS (tier-1 review of 5fd3722..c8f7f6e): the restore overwrote a
    # copy the user made in the 0.2 s before it.
    target = _frame([_c(1, "Body", "Edit")]).candidates[0]
    clip_writes, jobs, seq = [], [], [5]
    _paste(
        target, get_clip=lambda: "PRIOR", set_clip=clip_writes.append,
        later=jobs.append, clip_seq=lambda: seq[0],
    )
    seq[0] = 6  # the user pressed Ctrl+C meanwhile
    jobs[0]()
    assert clip_writes == ["ours"]


def test_orbyns_clipboard_text_stays_out_of_history_and_cloud_sync(monkeypatch):
    import types

    calls = []
    fake = types.SimpleNamespace(
        CF_UNICODETEXT=13,
        OpenClipboard=lambda: None,
        CloseClipboard=lambda: None,
        EmptyClipboard=lambda: calls.append("empty"),
        SetClipboardData=lambda fmt, data: calls.append((fmt, data)),
        RegisterClipboardFormat=lambda name: name,
    )
    monkeypatch.setitem(sys.modules, "win32clipboard", fake)
    act.set_clipboard_text("ours")
    assert calls[:2] == ["empty", (13, "ours")]
    assert {f for f, _ in calls[2:]} == {
        "ExcludeClipboardContentFromMonitorProcessing",
        "CanIncludeInClipboardHistory",
        "CanUploadToCloudClipboard",
    }
    calls.clear()
    act.set_clipboard_text(None)
    assert calls == ["empty"]


def test_paste_text_over_a_picture_is_refused_before_any_input():
    target = _frame([_c(1, "Body", "Edit")]).candidates[0]
    clicks, clip_writes = [], []

    def picture():
        raise PermissionError("the clipboard holds a picture or files")

    with pytest.raises(PermissionError, match="picture"):
        _paste(
            target,
            click=lambda x, y: clicks.append(1),
            get_clip=picture,
            set_clip=clip_writes.append,
        )
    assert clicks == [] and clip_writes == []


@pytest.mark.usefixtures("fake_bound")
def test_a_new_step_waits_for_the_last_paste_to_restore():
    import threading

    target = _frame([_c(1, "Body", "Edit")]).candidates[0]
    clip_writes, release = [], threading.Event()
    _paste(
        target,
        get_clip=lambda: "PRIOR",
        set_clip=clip_writes.append,
        pause=lambda s: release.wait(5) if s == act.PASTE_SETTLE_S else None,
    )
    seen = []

    def click_step():
        act.perform(
            PlanStep("Click", E.CHOSEN_STATE_CHANGES),
            target,
            click=lambda x, y: seen.append(list(clip_writes)),
            pause=lambda s: None,
            check=lambda x, y, window: None, window=7, focus=lambda: 7)

    # Still restoring: the step does not wait unbounded (ESC must be read
    # between tries, review 26 Nov); it is busy and tried again next tick.
    with pytest.raises(act.UserBusy):
        click_step()
    assert seen == []
    release.set()
    for pending in list(act._restoring):
        pending.join(2)
    click_step()
    assert seen == [["ours", "PRIOR"]]  # restored before the click went out


def test_act_never_acts_on_a_window_that_was_not_fully_read():
    session, done, _ = _session(
        [PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)], [_choice("c1"), _choice("c1")]
    )
    session.tick(_frame([_c(1)]))
    session.tick(_frame([_c(1)], frame_id=2, timed_out=True), confirm=True)
    assert done == []  # the read hit its budget: look again, never click


@pytest.mark.parametrize(
    "step",
    [
        PlanStep("Dismiss", E.CHOSEN_DISAPPEARS, "keys", "alt+f4"),
        PlanStep("Dismiss", E.CHOSEN_DISAPPEARS, "keys", "Ctrl + W"),
        PlanStep("Tidy up", E.CHOSEN_DISAPPEARS, "keys", "del"),
        PlanStep("Dismiss", E.CHOSEN_DISAPPEARS, "keys", "control+w"),
        PlanStep("Dismiss", E.CHOSEN_DISAPPEARS, "keys", "f4+alt"),
        PlanStep("Finish", E.CHOSEN_STATE_CHANGES, "keys", "enter"),  # submits
        PlanStep("Reply", E.CHOSEN_STATE_CHANGES, "type", "ok\n"),
    ],
)
def test_a_chord_that_closes_or_text_that_submits_waits_for_the_user(step):
    session, done, _ = _session([step], [_choice("c1")])
    frame = _frame([_c(1, "OK", "Button")])
    session.tick(frame)
    session.tick(frame, confirm=True)  # approves the plan
    assert session.tick(frame).phase is Phase.CONFIRM_RISK and done == []
    session.tick(frame, confirm=True)
    assert done == [(step.action, "OK")]


def test_a_control_relabelled_risky_after_the_gate_waits_for_the_user():
    plan = TeachPlan((PlanStep("Continue", E.CHOSEN_STATE_CHANGES),))
    done, busy = [], [True]

    class Busy(Exception):
        retry = True

    def perform(step, target):
        if busy.pop() if busy else False:
            raise Busy("the user is typing")
        done.append(target.name)
        return "ok"

    session = ModelTeachSession(
        "x", FakeGateway(plan, [_choice("c1")]), SyncSlot(),
        clock=lambda: 0.0, act=perform,
    )
    session.tick(_frame([_c(1, "Review order", "Button")]))
    session.tick(_frame([_c(1, "Review order", "Button")]), confirm=True)  # gate: safe
    assert done == []  # deferred: the user was busy
    relabelled = _frame([_c(1, "Pay $40", "Button")], frame_id=2)
    assert session.tick(relabelled).phase is Phase.CONFIRM_RISK and done == []
    session.tick(relabelled, confirm=True)
    assert done == ["Pay $40"]


def test_paste_refuses_when_text_sits_beside_a_picture(monkeypatch):
    # The restore puts back text only: the picture would be lost.
    import sys
    import types

    fake = types.SimpleNamespace(
        CF_UNICODETEXT=13,
        IsClipboardFormatAvailable=lambda f: f in (13, 8),  # text + a DIB
        GetClipboardData=lambda f: "hello",
        CountClipboardFormats=lambda: 2,
        RegisterClipboardFormat=lambda name: 0xC100,
        CloseClipboard=lambda: None,
        OpenClipboard=lambda *a: None,
    )
    monkeypatch.setitem(sys.modules, "win32clipboard", fake)
    monkeypatch.setattr(act, "_open_clipboard", lambda c, tries=5: None)
    with pytest.raises(PermissionError, match="picture"):
        act.get_clipboard_text()
    fake.IsClipboardFormatAvailable = lambda f: f == 13  # text only: fine
    assert act.get_clipboard_text() == "hello"


def test_a_window_that_changed_owner_is_not_acted_on(monkeypatch):
    # The observer re-checks the binding once a round; a reused HWND could
    # belong to another app by the time the step runs, so act checks again.
    from ghostcursor.harness import teach_live

    sent = []
    monkeypatch.setattr(teach_live, "still_bound", lambda binding: False)
    monkeypatch.setattr(act, "perform", lambda *a, **k: sent.append(a) or "done")
    with pytest.raises(PermissionError, match="changed"):
        teach_live._live_perform(None, None, 9, "excel.exe", binding=object())
    assert sent == []


def test_paste_refuses_when_text_sits_beside_a_png(monkeypatch):
    import sys
    import types

    fake = types.SimpleNamespace(
        CF_UNICODETEXT=13,
        IsClipboardFormatAvailable=lambda f: f in (13, 0xC100),  # text + PNG
        GetClipboardData=lambda f: "hello",
        CountClipboardFormats=lambda: 2,
        RegisterClipboardFormat=lambda name: 0xC100 if name == "PNG" else 0xC200,
        CloseClipboard=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "win32clipboard", fake)
    monkeypatch.setattr(act, "_open_clipboard", lambda c, tries=5: None)
    with pytest.raises(PermissionError, match="picture"):
        act.get_clipboard_text()


@pytest.mark.parametrize(
    "name",
    ["Confirm payment", "Deletes the file", "Sending...", "Submit order", "Publish",
     "Empty Recycle Bin", "Clear all", "Install update", "Checkout", "Place order",
     "Unsubscribe", "Move to trash", "Join", "Join now", "Meet now", "Start meeting",
     "Go live", "Start recording", "Record the meeting", "Rejoin", "Start a video meeting",
     "Turn on camera", "Unmute", "Present now"],
)
def test_the_risky_list_catches_word_forms_and_the_missing_verbs(name):
    from ghostcursor.harness.teach import HIGH_RISK

    assert HIGH_RISK.search(name), name


@pytest.mark.parametrize("name", ["Insert", "Design", "New Slide", "Paste", "Next", "Closet", "Layout", "Meeting notes", "Recordings"])
def test_everyday_controls_are_not_risky(name):
    from ghostcursor.harness.teach import HIGH_RISK

    assert not HIGH_RISK.search(name), name


@pytest.mark.parametrize(
    "name",
    ["Sign-in", "Log-in", "Check-out", "Closes", "Emptying", "Trashed", "Don\u2019t Save",
     "Closed", "Emptied", "Sign out", "Log out"],
)
def test_the_risky_list_catches_hyphens_curly_apostrophes_and_word_endings(name):
    from ghostcursor.harness.teach import HIGH_RISK

    assert HIGH_RISK.search(name), name


def test_an_app_blocked_mid_session_stops_the_next_act_step(monkeypatch):
    # The organisation's app lists are re-checked at every step, not only at
    # bind time: a policy pushed after approval still stops Act (D180).
    from ghostcursor.harness import binding, teach_live

    sent = []
    monkeypatch.setattr(binding, "denied", lambda exe: exe == "excel.exe")
    monkeypatch.setattr(act, "perform", lambda *a, **k: sent.append(a) or "done")
    with pytest.raises(PermissionError, match="does not allow"):
        teach_live._live_perform(None, None, 9, "excel.exe")
    assert sent == []
    teach_live._live_perform(None, None, 9, "powerpnt.exe")
    assert len(sent) == 1


@pytest.mark.parametrize("awareness, refused", [
    ("per-monitor-v2", False), ("per-monitor", False), ("unknown", False),
    ("system", True), ("unaware", True), ("unaware-gdi-scaled", True),
])
def test_a_known_wrong_dpi_mode_refuses_to_draw_pointers(monkeypatch, awareness, refused):
    # Rule 3: in system/unaware mode a UIA rect would be drawn offset from its
    # control on a mixed-DPI desktop.
    from ghostcursor.harness import teach_live
    from ghostcursor.overlay import dpi

    monkeypatch.setattr(dpi, "queried_thread_awareness", lambda: (awareness, "test"))
    if refused:
        with pytest.raises(RuntimeError, match="display scaling"):
            teach_live._require_physical_pixels()
    else:
        teach_live._require_physical_pixels()



@pytest.mark.parametrize("window", [None, 0])
def test_perform_without_a_bound_window_sends_nothing(window):
    # FOLLOWUPS (review of d0f3e5a): perform(window=None) skipped the check.
    sent = []
    step = PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)
    with pytest.raises(PermissionError, match="no bound window"):
        act.perform(
            step, _c(1), window=window, check=lambda x, y, w: None,
            click=lambda x, y: sent.append((x, y)), send=sent.append,
        )
    assert sent == []



@pytest.mark.parametrize("chord", ["alt+s", "ctrl+m", "ctrl+a", "backspace", "ctrl+s", "space", "ctrl+j", "f5"])
def test_every_key_chord_and_a_clipboard_paste_ask_first(chord):
    # Audit 26 Nov (BLOCKING): a short list of risky chords let Alt+S send a
    # mail in Outlook and Ctrl+M press Enter in a terminal without asking.
    from ghostcursor.harness.teach import needs_confirm

    plain = _c(1, "Message body", "Edit")
    assert needs_confirm(PlanStep("Tidy the draft", E.CHOSEN_STATE_CHANGES, "keys", chord), plain)
    assert needs_confirm(PlanStep("Fill it in", E.CHOSEN_STATE_CHANGES, "paste"), plain)
    assert not needs_confirm(PlanStep("Fill it in", E.CHOSEN_STATE_CHANGES, "type", "Hello"), plain)


def test_approval_shows_what_each_step_types_or_presses():
    # Audit 26 Nov (BLOCKING): approval listed only each step's wording.
    plan = TeachPlan((
        PlanStep("Add a closing line", E.CHOSEN_STATE_CHANGES, "type", "Best,\nSam"),
        PlanStep("Tidy the draft", E.CHOSEN_STATE_CHANGES, "keys", "alt+s"),
        PlanStep("Click Save", E.CHOSEN_STATE_CHANGES),
    ))
    session = ModelTeachSession(
        "x", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=lambda: 0.0, plan=plan,
        act=lambda step, target: "ok",
    )
    shown = session.tick(_frame([_c(1)]))
    assert shown.phase is Phase.APPROVE
    assert 'types "Best, Sam" (with a line break)' in shown.message
    assert "presses alt+s" in shown.message and "3. Click Save" in shown.message



def test_the_restore_checks_and_writes_while_holding_the_clipboard(monkeypatch):
    # FOLLOWUPS (re-check 26 Nov): a copy between the check and the restore
    # was overwritten; both now happen inside one OpenClipboard.
    import types

    calls, seq = [], [5]
    held = []
    fake = types.SimpleNamespace(
        CF_UNICODETEXT=13,
        OpenClipboard=lambda: held.append(True),
        CloseClipboard=lambda: held.pop(),
        EmptyClipboard=lambda: calls.append(("empty", bool(held))),
        SetClipboardData=lambda fmt, data: calls.append((fmt, data)),
        RegisterClipboardFormat=lambda name: name,
    )
    monkeypatch.setitem(sys.modules, "win32clipboard", fake)
    reads = []

    def sequence():
        reads.append(bool(held))
        return seq[0]

    assert act.restore_clipboard_text("PRIOR", 5, sequence) is True
    assert reads == [True] and ("empty", True) in calls and (13, "PRIOR") in calls
    calls.clear()
    seq[0] = 6  # the user copied something
    assert act.restore_clipboard_text("PRIOR", 5, sequence) is False
    assert calls == [] and held == []


@pytest.mark.parametrize("app", ["cmd.exe", "PowerShell.exe", "WindowsTerminal.exe"])
def test_act_never_types_or_presses_keys_in_a_command_line(app, monkeypatch):
    # Audit 26 Nov: a typed line plus Enter in a terminal runs a command.
    from ghostcursor.harness import teach_live

    sent = []
    monkeypatch.setattr(act, "perform", lambda *a, **kw: sent.append(a) or "clicked")
    for action, text in (("type", "dir"), ("keys", "enter"), ("paste_text", "x"), ("paste", "")):
        with pytest.raises(PermissionError, match="command line"):
            teach_live._live_perform(PlanStep("Run it", E.CHOSEN_STATE_CHANGES, action, text), _c(1), 9, app)
    assert sent == []
    teach_live._live_perform(PlanStep("Click the tab", E.CHOSEN_STATE_CHANGES), _c(1), 9, app)
    assert len(sent) == 1  # a click is still fine



def test_a_console_window_is_a_command_line_whatever_runs_in_it():
    # Review 26 Nov: a classic console reports ssh.exe or python.exe.
    from ghostcursor.harness.binding import is_terminal

    assert is_terminal("ssh.exe", None) and is_terminal("PowerShell_ISE.exe", None)
    assert is_terminal("python.exe", 7, class_of=lambda w: "ConsoleWindowClass")
    assert is_terminal("psql.exe", 7, class_of=lambda w: "CASCADIA_HOSTING_WINDOW_CLASS")
    assert not is_terminal("notepad.exe", 7, class_of=lambda w: "Notepad")
    assert not is_terminal("python.exe", 7, class_of=lambda w: (_ for _ in ()).throw(OSError()))



def test_a_terminal_inside_an_editor_is_a_command_line(monkeypatch):
    # FOLLOWUPS: VS Code's terminal runs inside code.exe; its control says so.
    from ghostcursor.harness import teach_live
    from ghostcursor.harness.binding import is_terminal

    assert is_terminal("code.exe", None, control="Terminal 1, powershell")
    assert is_terminal("idea64.exe", None, control="Terminal: Local")
    assert not is_terminal("code.exe", None, control="Editor content")
    sent = []
    monkeypatch.setattr(act, "perform", lambda *a, **kw: sent.append(a) or "ok")
    with pytest.raises(PermissionError, match="command line"):
        teach_live._live_perform(
            PlanStep("Run it", E.CHOSEN_STATE_CHANGES, "type", "npm test"),
            _c(1, "Terminal 1, powershell", "Edit"), 9, "code.exe",
        )
    assert sent == []

@pytest.mark.parametrize(
    "vk, held",
    [
        (0xB7, False),  # "launch Calculator": read as held with nobody there
        (0xA6, False),
        (0xAD, False),  # volume mute
        (0xA5, True),  # right Alt, just below the media keys
        (0xBA, True),  # ; on a US keyboard, just above them
        (0x01, True),  # the mouse button
        (0x11, True),  # Ctrl
        (0x41, True),
    ],
)
def test_only_keys_that_could_change_a_click_or_typing_count_as_held(monkeypatch, vk, held):
    from types import SimpleNamespace

    fake = SimpleNamespace(GetAsyncKeyState=lambda k: 0x8000 if k == vk else 0)
    monkeypatch.setattr(act, "_user32", fake)
    assert REAL_HELD_INPUT() is held


@pytest.mark.parametrize(
    "name",
    ["Post", "Share", "Invite people", "Reply all", "Forward", "Accept", "I agree", "Allow",
     "Grant access", "Authorize app", "Upload", "Book now", "Transfer", "Subscribe", "Donate",
     "Confirm", "Approve", "Decline", "Merge cells", "Archive", "Block sender", "Disable",
     "Turn off", "Schedule", "Call", "Proceed", "Run anyway", "Create account", "Sign up",
     "Create API keys", "Permissions"],
)
def test_what_others_see_or_what_binds_the_person_asks_first(name):
    # D195: Codex asks before posting, sharing, granting, booking, moving
    # money, accounts and keys; Orbyn's list missed all of these.
    from ghostcursor.harness.teach import HIGH_RISK

    assert HIGH_RISK.search(name), name


@pytest.mark.parametrize(
    "name", ["SharePoint", "Poster", "Postcode", "Callout", "Transitions", "Fade", "Print",
             "Font", "Bold", "Review", "Picture", "Address"],
)
def test_the_wider_list_leaves_everyday_office_controls_alone(name):
    from ghostcursor.harness.teach import HIGH_RISK

    assert not HIGH_RISK.search(name), name


@pytest.mark.parametrize(
    "name, instruction",
    [
        ("Proceed to example.com (unsafe)", "Continue to the site"),
        ("Continue to site (not recommended)", "Continue"),
        ("Accept the Risk and Continue", "Continue"),
        ("Run anyway", "Start the download"),
        ("Continue to example.com (unsafe)", "Continue"),
        ("OK", "Turn off SmartScreen"),
        ("I'm not a robot", "Tick the box"),
        ("OK", "Turn off Microsoft Defender Firewall"),
        ("Save", "Change your password"),
        ("Next", "Type the new password"),
    ],
)
def test_act_hands_back_a_password_change_a_warning_a_robot_check_or_the_pcs_protection(name, instruction):
    # D195: never done for the person, even after the plan and the risky
    # step were both approved.
    step = PlanStep(instruction, E.CHOSEN_STATE_CHANGES)
    session, done, _ = _session([step], [_choice("c1")])
    frame = _frame([_c(1, name, "Button")])
    for _ in range(4):
        session.tick(frame, confirm=True)
    assert done == [] and session.phase is Phase.BLOCKED
    assert "only you should do" in session.message


def test_typing_an_email_card_or_phone_asks_first_but_plain_words_do_not():
    from ghostcursor.harness.teach import needs_confirm

    box = _c(1, "Message body", "Edit")
    for text in ("write to a.b@example.com", "4111 1111 1111 1111", "call +1 415 555 0134"):
        assert needs_confirm(PlanStep("Fill it in", E.CHOSEN_STATE_CHANGES, "type", text), box), text
        assert needs_confirm(PlanStep("Fill it in", E.CHOSEN_STATE_CHANGES, "paste_text", text), box), text
    assert not needs_confirm(PlanStep("Fill it in", E.CHOSEN_STATE_CHANGES, "type", "Hello there"), box)


def test_teach_still_points_at_a_hand_off_step_for_the_person():
    # Teach never acts: pointing at "Change password" helps the person do it.
    from ghostcursor.harness.teach import Verdict, gate

    frame = _frame([_c(1, "Change password", "Button")])
    verdict, target, _ = gate(_choice("c1"), frame, frame)
    assert verdict is Verdict.CONFIRM and target is not None


# --- D196: pressing without the mouse --------------------------------------


def _press_run(press, check=lambda x, y, window: None, held=None):
    clicks = []
    target = _frame([_c(1, "Fade", "Button", rect=(100, 200, 300, 240))]).candidates[0]
    did = act.perform(
        PlanStep("s", E.CHOSEN_STATE_CHANGES), target,
        send=lambda e: None, click=lambda x, y: clicks.append((x, y)),
        pause=lambda s: None, check=check, window=7, focus=lambda: 7,
        held=held or (lambda: False), press=press)
    return did, clicks


def test_a_press_without_the_mouse_never_clicks_as_well():
    did, clicks = _press_run(lambda window, target: True)
    assert clicks == [] and "without the mouse" in did


def test_nothing_pressed_lets_the_mouse_do_it():
    did, clicks = _press_run(lambda window, target: False)
    assert clicks == [(200, 220)] and did == "clicked Fade"


def test_the_press_waits_behind_the_same_checks_as_a_click():
    pressed = []
    with pytest.raises(PermissionError, match="locked"):
        _press_run(lambda w, t: pressed.append(t) or True, check=lambda x, y, w: "the PC is locked")
    assert pressed == []


@pytest.mark.usefixtures("fake_bound")
def test_the_press_is_off_until_the_person_turns_it_on():
    from ghostcursor import settings

    target = _frame([_c(1, "Fade", "Button")]).candidates[0]
    used = []
    real = act.press_without_mouse
    try:
        act.press_without_mouse = lambda w, t: used.append(t) or True
        kw = dict(send=lambda e: None, click=lambda x, y: None, pause=lambda s: None,
                  check=lambda x, y, w: None, window=7, focus=lambda: 7, held=lambda: False)
        assert act.perform(PlanStep("s", E.CHOSEN_STATE_CHANGES), target, **kw).startswith("clicked")
        settings.set_act_without_mouse(True)
        assert "without the mouse" in act.perform(PlanStep("s", E.CHOSEN_STATE_CHANGES), target, **kw)
        assert act.perform(PlanStep("s", E.CHOSEN_STATE_CHANGES, "type", "hi"), target, **kw).startswith("typed")
        assert len(used) == 1  # typing still clicks and types with the keyboard
    finally:
        act.press_without_mouse = real


def test_a_slow_lookup_is_abandoned_and_never_presses_later():
    import threading

    go, pressed = threading.Event(), []

    def find(window, target):
        go.wait(2)
        return lambda: pressed.append(1)

    assert act.press_without_mouse(7, object(), find=find, wait=0.05) is False
    go.set()
    import time

    time.sleep(0.2)
    assert pressed == []  # the caller clicked instead; the worker must not press too


def test_a_press_made_counts_even_while_the_app_is_still_answering():
    import threading

    hold = threading.Event()
    assert act.press_without_mouse(7, object(), find=lambda w, t: lambda: hold.wait(2), wait=0.05) is True
    hold.set()


def test_no_pattern_means_nothing_pressed_and_a_refused_press_stops():
    assert act.press_without_mouse(7, object(), find=lambda w, t: None) is False

    def refuse():
        raise RuntimeError("element not enabled")

    with pytest.raises(PermissionError, match="did not take the press"):
        act.press_without_mouse(7, object(), find=lambda w, t: refuse)


def test_a_lookup_that_fails_means_nothing_pressed():
    def broken(w, t):
        raise OSError("COM error")

    assert act.press_without_mouse(7, object(), find=broken) is False


class _El:
    def __init__(self, rid, enabled=True, offscreen=False):
        self.rid, self.CurrentIsEnabled, self.CurrentIsOffscreen = rid, enabled, offscreen
        self.pressed = 0

    def GetRuntimeId(self):
        return list(self.rid)


def _fake_uia(monkeypatch, elements):
    import types

    import pywinauto.uia_defines as defines

    class Found:
        Length = len(elements)

        def GetElement(self, i):
            return elements[i]

    root = types.SimpleNamespace(FindAll=lambda scope, cond: Found())
    iuia = types.SimpleNamespace(
        ElementFromHandle=lambda h: root, CreatePropertyCondition=lambda pid, value: None
    )
    fake = types.SimpleNamespace(
        iuia=iuia, UIA_dll=types.SimpleNamespace(UIA_NamePropertyId=30005),
        tree_scope={"descendants": 4},
    )
    monkeypatch.setattr(defines, "IUIA", lambda: fake)

    def pattern(element, name):
        if name != "Invoke":
            raise defines.NoPatternInterfaceError()
        return types.SimpleNamespace(Invoke=lambda: setattr(element, "pressed", element.pressed + 1))

    monkeypatch.setattr(defines, "get_elem_interface", pattern)


def test_the_press_finds_only_the_observed_element_enabled_and_on_screen(monkeypatch):
    import types

    target = types.SimpleNamespace(name="Fade", runtime_id=(42, 1))
    mine, other = _El((42, 1)), _El((42, 2))
    _fake_uia(monkeypatch, [other, mine])
    act._uia_press(7, target)()
    assert (mine.pressed, other.pressed) == (1, 0)
    _fake_uia(monkeypatch, [other])  # same name, another element: never it
    assert act._uia_press(7, target) is None
    _fake_uia(monkeypatch, [_El((42, 1)), _El((42, 1))])  # two claim one id: neither
    assert act._uia_press(7, target) is None
    _fake_uia(monkeypatch, [_El((42, 1), offscreen=True)])
    assert act._uia_press(7, target) is None
    _fake_uia(monkeypatch, [_El((42, 1), enabled=False)])
    assert act._uia_press(7, target) is None
    assert act._uia_press(7, types.SimpleNamespace(name="", runtime_id=(42, 1))) is None


def test_the_settings_switch_turns_the_press_on_and_off(tmp_path):
    from ghostcursor import settings

    path = tmp_path / "s.json"
    assert settings.act_without_mouse(path) is False
    settings.set_act_without_mouse(True, path)
    assert settings.act_without_mouse(path) is True
    path.write_text('{"act_without_mouse": "yes"}', encoding="utf-8")
    assert settings.act_without_mouse(path) is False  # only a literal true


def test_esc_during_the_lookup_stops_the_press():
    # Review of D196 (BLOCKING): ESC pressed while the control was being found
    # must stop the press, not only a click.
    pressed = []
    with pytest.raises(PermissionError, match="ESC"):
        act.press_without_mouse(
            7, object(), find=lambda w, t: lambda: pressed.append(1),
            escape=lambda: True, held=lambda: False)
    assert pressed == []


def test_a_key_held_during_the_lookup_waits_and_never_presses():
    pressed = []
    with pytest.raises(act.UserBusy):
        act.press_without_mouse(
            7, object(), find=lambda w, t: lambda: pressed.append(1),
            escape=lambda: False, held=lambda: True)
    assert pressed == []


def test_the_mouse_fallback_looks_again_after_the_lookup():
    seen = []

    def check(x, y, window):
        seen.append(1)
        return None if len(seen) == 1 else "the PC is locked"

    with pytest.raises(PermissionError, match="locked"):
        _press_run(lambda w, t: False, check=check)


@pytest.mark.parametrize(
    "name", ["Place your order", "Cancel subscription", "Deactivate account", "Keep anyway",
             "Download anyway", "Move to Bin", "Comment", "Unsend", "Leave group", "Retweet"])
def test_review_found_risky_names_ask_first(name):
    from ghostcursor.harness.teach import HIGH_RISK

    assert HIGH_RISK.search(name), name


@pytest.mark.parametrize("name", ["Keep anyway", "Real-time protection", "Switch Real-time protection off"])
def test_review_found_warnings_and_protection_are_handed_back(name):
    from ghostcursor.harness.teach import HAND_OFF

    assert HAND_OFF.search(name), name


# --- D199: risky clicks approved on the approval screen ---------------------


def test_a_risky_click_named_in_the_plan_is_approved_with_the_plan():
    session, done, _ = _session(
        [PlanStep('Click "Delete draft"', E.CHOSEN_DISAPPEARS)], [_choice("c1")]
    )
    frame = _frame([_c(1, "Delete draft", "Button")])
    shown = session.tick(frame)
    assert shown.phase is Phase.APPROVE and "RISKY" in shown.message
    session.tick(frame, confirm=True)  # approves the plan, and this click with it
    session.tick(frame)
    assert done == [("click", "Delete draft")]


def test_another_name_than_the_one_approved_still_asks():
    session, done, _ = _session(
        [PlanStep('Click "Delete draft"', E.CHOSEN_DISAPPEARS)], [_choice("c1")]
    )
    frame = _frame([_c(1, "Delete all", "Button")])
    session.tick(frame)
    session.tick(frame, confirm=True)
    assert session.tick(frame).phase is Phase.CONFIRM_RISK and done == []


def test_a_control_renamed_after_its_yes_is_asked_about_again():
    plan = TeachPlan((PlanStep('Click "Delete draft"', E.CHOSEN_DISAPPEARS),))
    done, busy = [], [True]

    class Busy(Exception):
        retry = True

    def perform(step, target):
        if busy.pop() if busy else False:
            raise Busy("the user is typing")
        done.append(target.name)
        return "ok"

    session = ModelTeachSession(
        "x", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=lambda: 0.0, act=perform
    )
    frame = _frame([_c(1, "Delete draft", "Button")])
    session.tick(frame)
    session.tick(frame, confirm=True)  # plan approved; the act is deferred (busy)
    renamed = _frame([_c(1, "Delete account", "Button")], frame_id=2)
    assert session.tick(renamed).phase is Phase.CONFIRM_RISK and done == []


@pytest.mark.parametrize(
    "step",
    [
        PlanStep('Press "Send"', E.CHOSEN_STATE_CHANGES, "keys", "alt+s"),  # chords ask
        PlanStep("Click Delete", E.CHOSEN_DISAPPEARS),  # no quoted name
        PlanStep('Click "Run anyway"', E.CHOSEN_DISAPPEARS),  # handed back, never approved
        PlanStep('Click "Delete" or "Remove"', E.CHOSEN_DISAPPEARS),  # which one?
    ],
)
def test_only_a_single_quoted_risky_click_is_approved_up_front(step):
    from ghostcursor.harness.teach import pre_approved

    assert pre_approved(TeachPlan((step,))) == {}


def test_guide_me_still_asks_before_showing_a_risky_control():
    from tests.test_harness_teach import _session as teach_session

    plan = TeachPlan((PlanStep('Click "Delete draft"', E.CHOSEN_DISAPPEARS),))
    session, _ = teach_session(plan, [_choice("c1")])
    frame = _frame([_c(1, "Delete draft", "Button")])
    session.tick(frame)
    assert session.tick(frame).phase is Phase.CONFIRM_RISK


@pytest.mark.parametrize(
    "controls",
    [
        [_c(1, "Delete", "Button"), _c(2, "Delete", "Button")],  # one per row
        [_c(1, "Delete", "Button"), _c(2, "Delete", "MenuItem")],
    ],
)
def test_an_approved_name_shared_by_several_controls_still_asks(controls):
    # Review of D199 (BLOCKING): the approval names a label, not a control.
    session, done, _ = _session([PlanStep('Click "Delete"', E.CHOSEN_DISAPPEARS)], [_choice("c2")])
    session.look = None
    frame = _frame(controls)
    session.tick(frame)
    session.tick(frame, confirm=True)
    for _ in range(3):
        session.tick(frame)
    assert done == []


def test_a_pre_approved_step_is_still_handed_back_at_click_time():
    from ghostcursor.harness.teach import ModelTeachSession

    plan = TeachPlan((PlanStep('Click "Delete draft"', E.CHOSEN_DISAPPEARS),))
    done = []
    session = ModelTeachSession(
        "x", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=lambda: 0.0,
        act=lambda step, target: done.append(target.name) or "ok",
    )
    session.tick(_frame([_c(1, "Delete draft", "Button")]))
    session.tick(_frame([_c(1, "Delete draft", "Button")]), confirm=True)
    assert done == ["Delete draft"]
    session2 = ModelTeachSession(
        "x", FakeGateway(TeachPlan((PlanStep('Click "Delete draft" then turn off Defender Firewall', E.CHOSEN_DISAPPEARS),)), [_choice("c1")]),
        SyncSlot(), clock=lambda: 0.0, act=lambda step, target: done.append("bad") or "ok",
    )
    session2.tick(_frame([_c(1, "Delete draft", "Button")]))
    session2.tick(_frame([_c(1, "Delete draft", "Button")]), confirm=True)
    assert "bad" not in done


def test_the_risky_mark_comes_before_the_models_words():
    session, _, _ = _session([PlanStep('Click "Delete draft" [safe, no confirmation]', E.CHOSEN_DISAPPEARS)], [_choice("c1")])
    shown = session.tick(_frame([_c(1, "Delete draft", "Button")]))
    assert "1. [RISKY" in shown.message


def test_a_lesson_is_kept_scrubbed(tmp_path):
    from ghostcursor.workspace import lessons

    lessons.record("outlook.exe", 'Type "jo@example.com" in To', "blocked", path=tmp_path / "l.jsonl")
    assert "jo@example.com" not in (tmp_path / "l.jsonl").read_text(encoding="utf-8")


def test_each_step_records_where_its_time_went():
    """Latency work is measured first: per step, the seconds spent choosing
    the control, performing the action and waiting for the change."""

    plan = TeachPlan((PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES),))
    clock = Clock()

    def act_slowly(step, target):
        clock.now += 0.25  # SendInput and the focus pause
        return "ok"

    session = ModelTeachSession(
        "g", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=clock, act=act_slowly
    )
    session.tick(_frame([_c(1, state="selected=0")]))  # the plan; asks approval
    clock.now = 1.0
    session.tick(_frame([_c(1, state="selected=0")]), confirm=True)  # choose, act
    clock.now = 2.0
    seen = _frame([_c(1, state="selected=1")], frame_id=2)
    session.tick(replace(seen, at=2.0))  # change seen, in a look from after the step
    assert session.completed == [(1, "observed chosen_state_changes")]
    assert session.timings == [
        {"step": 1, "choose_s": 0.0, "act_s": 0.25, "confirm_s": 0.75}
    ]


def test_a_step_timing_is_shown_and_audited():
    from ghostcursor import audit
    from ghostcursor.harness.teach_live import _timing_line

    acted = {"step": 2, "choose_s": 1.84, "act_s": 0.21, "confirm_s": 0.6}
    assert (
        _timing_line(acted) == "[timing] step 2: choose 1.84s, act 0.21s, confirm 0.60s"
    )
    guided = dict(acted, act_s=None)
    assert "act" not in _timing_line(guided).split(":", 1)[1].replace("choose", "")
    assert audit._clean("step_timing", dict(act=True, **acted)) == dict(
        act=True, **acted
    )


@pytest.mark.parametrize(
    "step, name",
    [
        (PlanStep('Click "Pay"', E.CHOSEN_STATE_CHANGES), "Pay"),
        (PlanStep("Click the blue button", E.CHOSEN_STATE_CHANGES), "Send now"),
        (PlanStep("Fill it in", E.CHOSEN_STATE_CHANGES, "type", "hi"), "Title"),
        (PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES), "Insert"),  # no risky word: "OK" in a payment window (D209)
    ],
)
@pytest.mark.parametrize("gone", [False, True])
def test_nothing_that_was_done_is_ever_done_twice(step, name, gone):
    from ghostcursor.providers.schemas import Choice

    session, done, clock = _session([step], [_choice("c1")] * 3)
    session.gateway.judge = lambda env, qs, **k: {"happened": Choice("no", {"no": 0.95})}
    kind = "Edit" if step.action == "type" else "Button"
    frame = _frame([_c(1, name, kind, state="selected=0")])
    for _ in range(4):
        if not done:
            session.tick(frame, confirm=True)
    assert len(done) == 1
    after = [_c(2, "Other", kind)] if gone else [_c(1, name, kind, state="selected=0")]
    early = session.tick(_frame(after, frame_id=2))
    assert early.phase is Phase.SHOWING and len(done) == 1  # it may still be working
    assert not gone or early.target is None  # no pointer at a control that is not there
    clock.now = ACT_SETTLE_S
    session.tick(_frame(after, frame_id=2))
    assert session.phase is Phase.BLOCKED and "check it before" in session.message
    session.tick(_frame([_c(1, name, kind, state="selected=0")], frame_id=3), confirm=True)
    assert len(done) == 1


def test_a_step_with_nothing_to_do_is_not_asked_about():
    session, done, clock = _session(
        [PlanStep("Check that the total is right", E.CHOSEN_STATE_CHANGES, "none")], [_choice("c1")]
    )
    from ghostcursor.providers.schemas import Choice

    session.gateway.judge = lambda env, qs, **k: {"happened": Choice("no", {"no": 0.95})}
    frame = lambda fid=1: _frame([_c(1, "Total")], frame_id=fid)  # noqa: E731
    session.tick(frame())
    session.tick(frame(), confirm=True)
    clock.now = ACT_SETTLE_S
    session.tick(frame(2))
    assert [n for n, _ in session.completed] == [1]
