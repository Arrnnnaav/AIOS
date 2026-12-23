"""Run history (Work) and Undo: each Guide me / Do it for me run is one
line with no control names; Undo drafts a plan to approve, never acts."""

from __future__ import annotations

import pytest

from ghostcursor.providers import ExpectedChange as E
from ghostcursor.providers import PlanStep, TeachPlan
from ghostcursor.workspace.app import App
from ghostcursor.workspace.brain import Brain
from ghostcursor.workspace.session import Workspace
from tests.test_how_to_guide import PLAN, Planner


def _app(tmp_path):
    return App("runs", make_workspace=lambda: Workspace("runs", Planner(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "r"))


def test_a_run_is_remembered_without_names_newest_first(tmp_path, monkeypatch):
    from ghostcursor.harness.teach import UNSEEN

    app = _app(tmp_path)
    try:
        plan = TeachPlan((PlanStep('Click "Pay $40" (Button)', E.CHOSEN_STATE_CHANGES),) * 3)
        app._remember_run(1, plan, ["EXCEL.EXE"], [(1, "done"), (2, "done")], 2, act=True)
        app._remember_run(1, plan, ["EXCEL.EXE"], [], 0, act=False)
        runs = app.state()["runs"]
        assert [r["mode"] for r in runs] == ["guide", "act"]
        assert runs[1] | {"at": 0} == {"at": 0, "mode": "act", "from_step": 1, "done": 2, "total": 3, "ended": "blocked", "apps": ["EXCEL.EXE"]}
        assert "Pay" not in str(runs)  # no control names
        seen = [(1, "observed title_changes"), (2, UNSEEN), (3, "you confirmed")]
        app._remember_run(1, plan, ["EXCEL.EXE"], seen, 0, act=True)
        assert app.runs()[0]["ended"] == "finished, but 1 step(s) showed no change"
    finally:
        app.close()


def test_a_run_stopped_early_is_not_called_finished(tmp_path):
    app = _app(tmp_path)
    try:
        plan = TeachPlan((PlanStep("x", E.CHOSEN_STATE_CHANGES),) * 3)
        app._remember_run(1, plan, ["a.exe"], [(1, "you confirmed")], 0, act=True)  # ESC after step 1
        assert app.runs()[0]["ended"] == "stopped"
        app._remember_run(1, plan, ["a.exe"], [(n, "you confirmed") for n in (1, 2, 3)], 0, act=True, checked="the result looks right")
        assert app.runs()[0]["ended"] == "finished; the result looks right"
    finally:
        app.close()


def _teaching(app, monkeypatch, run):
    from ghostcursor.harness import teach_live
    from ghostcursor.workspace import app as app_module

    monkeypatch.setattr(app_module, "_app_names", lambda hwnds: ["mail.exe"])
    monkeypatch.setattr(teach_live, "run_model_teach", run)
    app.ws.record_teach = lambda *a: "said"
    plan = TeachPlan((PlanStep("Send it to Ann", E.CHOSEN_STATE_CHANGES),) * 2)
    return app._teach(2, plan, [1], 5, act=True)  # from step 2 of the whole plan


def test_a_crash_mid_step_is_told_at_the_next_start_and_nothing_repeats(tmp_path, monkeypatch):
    import json

    app = _app(tmp_path)
    seen = {}

    def dies(*a, before_act, **k):
        before_act(1)
        before_act(2)
        seen["note"] = app._acting_path().read_text(encoding="utf-8")
        seen["copy"] = app._acting_path(), seen["note"]
        return 0

    try:
        _teaching(app, monkeypatch, dies)
        assert not app._acting_path().exists()  # a run that ended leaves no note
        count = len(app.runs())
    finally:
        app.close()
    assert json.loads(seen["note"])["step"] == 3 and "Ann" not in seen["note"]  # no plan text
    path, text = seen["copy"]
    path.write_text(text, encoding="utf-8")  # as if the process had died in that step
    again = _app(tmp_path)
    try:
        row = again.runs()[0]
        assert len(again.runs()) == count + 1 and row["done"] == 1 and row["apps"] == ["mail.exe"]
        assert row["ended"].startswith("interrupted at step 3, which may or may not have happened")
        assert not path.exists() and not again.busy
    finally:
        again.close()
    # An unreadable or damaged note never stops a start.
    for bad in ("{cut", "", "[]", text.replace('"at": ', '"at": Infinity, "x": ')):
        path.write_text(bad, encoding="utf-8")
        third = _app(tmp_path)
        try:
            assert len(third.runs()) == count + 1 and not path.exists()
        finally:
            third.close()


def test_an_ended_run_is_never_called_interrupted_when_saving_fails(tmp_path, monkeypatch):
    app = _app(tmp_path)

    def run(*a, before_act, **k):
        before_act(1)
        return 0

    def full(row):
        raise OSError("disk full")

    try:
        monkeypatch.setattr(app, "_save_run", full)
        with pytest.raises(OSError):
            _teaching(app, monkeypatch, run)
        assert not app._acting_path().exists()
    finally:
        app.close()


def test_undoing_a_run_that_broke_in_its_first_step_tells_jev_it_is_an_undo(tmp_path, monkeypatch):
    app, goals = _app(tmp_path), []

    def breaks(*a, before_act, **k):
        before_act(1)
        raise RuntimeError("the window went")

    def run(goal, *a, **k):
        goals.append(goal)
        return 0

    try:
        app._remember_run(1, PLAN, ["old.exe"], [(1, "done")], 0, act=True)
        with pytest.raises(RuntimeError):
            _teaching(app, monkeypatch, breaks)
        app.handle("undo_plan", {})
        asked = app.ws.gateway.envelopes[-1].trusted["goal"]
        assert "mail.exe" in asked and "it may have done one more" in asked  # not old.exe
        _teaching(app, monkeypatch, run)
        app.handle("plan_edit", {"verb": "add", "args": ["Check it"]})
        _teaching(app, monkeypatch, run)
        app.ws._propose(PLAN if app.ws.plan is not PLAN else TeachPlan((PlanStep("y", E.CHOSEN_STATE_CHANGES),)))
        _teaching(app, monkeypatch, run)
        assert goals == ["undo the changes Orbyn just made"] * 2 + [app.ws.goal]
    finally:
        app.close()


def test_a_run_that_breaks_is_remembered_too(tmp_path, monkeypatch):
    app = _app(tmp_path)

    def breaks(*a, before_act, **k):
        before_act(1)
        raise RuntimeError("the window went")

    try:
        with pytest.raises(RuntimeError):
            _teaching(app, monkeypatch, breaks)
        assert app.runs()[0]["ended"].startswith("interrupted at step 2")
        assert not app._acting_path().exists()
    finally:
        app.close()


def test_a_note_that_cannot_be_written_does_not_stop_the_work(tmp_path, monkeypatch):
    from ghostcursor import workspace

    app = _app(tmp_path)

    def full(*a):
        raise OSError("disk full")

    try:
        with monkeypatch.context() as m:
            m.setattr(workspace, "write_atomic", full)
            app._note_acting(1, 1, PLAN, ["a.exe"])
    finally:
        app.close()


def test_undo_drafts_a_plan_and_needs_an_act_run(tmp_path, monkeypatch):
    from ghostcursor.harness import binding

    app = _app(tmp_path)
    try:
        with pytest.raises(ValueError, match="no Do it for me run"):
            app.handle("undo_plan", {})
        app._remember_run(1, PLAN, ["notepad.exe"], [(1, "done")], 0, act=True)
        assert app.handle("undo_plan", {}) == {"steps": 1}
        envelope = app.ws.gateway.envelopes[-1]
        assert "Undo the changes Orbyn just made in notepad.exe (it did 1 step(s)" in envelope.trusted["goal"]
        assert app.ws.plan is PLAN  # proposed, to be approved; nothing was done
    finally:
        app.close()


def test_a_run_that_ended_early_offers_the_next_step_for_that_plan_only(tmp_path, monkeypatch):
    from ghostcursor.harness import teach_live

    app = _app(tmp_path)
    plan = TeachPlan((PlanStep("x", E.CHOSEN_STATE_CHANGES),) * 3)
    done, calls = [(1, "observed title_changes")], []

    def run(*a, outcome, **k):
        calls.append(1)
        outcome.extend(done)
        return 0

    try:
        monkeypatch.setattr(teach_live, "run_model_teach", run)
        app.ws._propose(plan)
        assert app.state()["resume"] == 0
        app._teach(1, plan, [], 5, act=False)
        assert app.state()["resume"] == 0  # guiding is not a run to carry on
        app._teach(1, plan, [], 5, act=True)
        assert app.state()["resume"] == 2 and len(calls) == 2  # offered, never started
        app.ws._propose(TeachPlan(plan.steps[1:]))
        assert app.state()["resume"] == 0  # an edited plan has other step numbers
        app.ws._propose(plan)
        done = [(n, "you confirmed") for n in (2, 3)]
        app._teach(2, plan, [], 5, act=True)
        assert app.state()["resume"] == 0  # reached the end
    finally:
        app.close()


def test_the_offer_follows_the_plan_that_ran_and_only_real_attempts(tmp_path, monkeypatch):
    from ghostcursor.harness import teach_live

    app = _app(tmp_path)
    plan, other = (TeachPlan((PlanStep(t, E.CHOSEN_STATE_CHANGES),) * 3) for t in "ab")
    does = lambda **k: None  # noqa: E731

    def run(*a, **k):
        does(**k)
        return 0

    try:
        monkeypatch.setattr(teach_live, "run_model_teach", run)
        app.ws._propose(plan)
        app._teach(1, plan, [], 5, act=True)
        assert app.state()["resume"] == 0  # ESC at the approval: nothing was tried
        does = lambda before_act, **k: before_act(1)  # noqa: E731
        app._teach(1, plan, [], 5, act=True)
        assert app.state()["resume"] == 1  # tried, and nobody saw it finish
        does = lambda **k: None  # noqa: E731
        app._teach(1, plan, [], 5, act=False)
        assert app.state()["resume"] == 1
        does = lambda outcome, **k: outcome.append((1, "you confirmed"))  # noqa: E731
        app._teach(1, plan, [], 5, act=False)
        assert app.state()["resume"] == 0  # moved on by hand
        does = lambda outcome, **k: (outcome.append((1, "x")), app.ws._propose(other))  # noqa: E731
        app._teach(1, plan, [], 5, act=True)
        assert app.ws.plan is other and app.state()["resume"] == 0
    finally:
        app.close()


def test_undo_takes_the_run_that_broke_in_its_first_step(tmp_path):
    app, needs = _app(tmp_path), []
    plan = TeachPlan((PlanStep("x", E.CHOSEN_STATE_CHANGES),) * 2)
    try:
        app._remember_run(1, plan, ["excel.exe"], [(1, "you confirmed"), (2, "you confirmed")], 0, act=True)
        app._remember_run(1, plan, ["word.exe"], [], 2, act=True, tried=[1])
        assert app.runs()[0]["tried"] is True and "tried" not in app.runs()[1]
        app.ws._plan_for = lambda need, **_k: needs.append(need) or plan
        app.handle("undo_plan", {})
        assert "word.exe" in needs[0] and "may have done one more" in needs[0]
    finally:
        app.close()
