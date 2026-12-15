"""D202 in the app: "Do it on a web page" starts a background web task only
when the page sends the person's approval of exactly what describe() showed;
it runs as one Activity job (the island's Stop ends it) and leaves its
outcome in the state. Nothing else in the app can start it."""

from __future__ import annotations

import threading

import pytest

from ghostcursor.harness import background
from ghostcursor.harness.drive import Result
from ghostcursor.workspace.app import App, JOB_KINDS
from ghostcursor.workspace.brain import Brain
from ghostcursor.workspace.session import Workspace
from tests.test_workspace_app import Gateway


@pytest.fixture
def app(tmp_path, monkeypatch):
    made = App(
        "trip",
        make_workspace=lambda: Workspace("trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=tmp_path / "briefs"),
    )
    yield made
    made.close()


def _wait(app):
    for _ in range(200):
        if not app.busy:
            return
        threading.Event().wait(0.01)
    raise AssertionError("the web task did not finish")


def test_describe_shows_what_will_be_approved(app):
    out = app.handle("web_task_describe", {"url": "example.org", "goal": "find the hours"})
    assert out["url"] == "https://example.org"
    assert out["text"] == background.describe("find the hours", "https://example.org")


@pytest.mark.parametrize("approved", [None, False, "true", 1, "yes"])
def test_it_never_starts_without_an_explicit_true_approval(app, monkeypatch, approved):
    monkeypatch.setattr(background, "web_task", lambda *a, **k: pytest.fail("started"))
    body = _approve(app)  # a valid code: only the approval itself is wrong
    if approved is None:
        del body["approved"]
    else:
        body["approved"] = approved
    with pytest.raises(PermissionError):
        app.handle("web_task", body)
    assert not app.busy


def _approve(app, url="https://example.org", goal="find the hours"):
    shown = app.handle("web_task_describe", {"url": url, "goal": goal})
    return {"url": shown["url"], "goal": goal, "approved": True, "code": shown["code"]}


def test_an_approved_task_runs_as_a_stoppable_activity_job(app, monkeypatch):
    seen = {}

    def fake(goal, url, *, gateway, approved, stop, **kw):
        seen.update(goal=goal, url=url, approved=approved, stopped_before=stop())
        seen["deny"] = kw.get("deny")
        app.handle("stop", {})  # the island's Stop
        seen["stopped_after"] = stop()
        return Result("stopped", steps=1)

    monkeypatch.setattr(background, "web_task", fake)
    app.handle("web_task", _approve(app))
    _wait(app)
    from ghostcursor.workspace.__main__ import DEFAULT_ACT_DENY

    assert seen.pop("deny") == tuple(DEFAULT_ACT_DENY)  # as app Act: never nothing
    assert seen == {"goal": "find the hours", "url": "https://example.org", "approved": True, "stopped_before": False, "stopped_after": True}
    assert app.activity[-1] == {"label": "Working on a web page", "state": "stopped"}
    assert app.state()["web_result"] == "stopped after 1 click(s)"


def test_a_refused_task_reports_why(app, monkeypatch):
    def fake(*a, **k):
        raise PermissionError("your organisation allows Orbyn to guide, not act")

    monkeypatch.setattr(background, "web_task", fake)
    app.handle("web_task", _approve(app, goal="g"))
    _wait(app)
    assert app.state()["web_result"] == "not done: your organisation allows Orbyn to guide, not act"


def test_no_routine_or_background_job_kind_can_start_it():
    assert "web" not in JOB_KINDS and "web_task" not in JOB_KINDS


def test_an_approval_covers_only_the_text_shown_once(app, monkeypatch):
    started = []
    monkeypatch.setattr(background, "web_task", lambda *a, **k: started.append(a) or Result("done"))
    for changed in ({"goal": "delete my account"}, {"url": "https://evil.example"}, {"code": "guess"}, {"code": None}):
        with pytest.raises(PermissionError):
            app.handle("web_task", {**_approve(app), **changed})
    body = _approve(app)
    tampered = {**body, "goal": "delete my account"}
    with pytest.raises(PermissionError):
        app.handle("web_task", tampered)
    with pytest.raises(PermissionError):
        app.handle("web_task", body)  # a tampered try burns the approval
    body = _approve(app)
    app.handle("web_task", body)
    _wait(app)
    with pytest.raises(PermissionError):
        app.handle("web_task", body)  # used once
    assert len(started) == 1


def test_an_approval_code_expires(app, monkeypatch):
    monkeypatch.setattr(background, "web_task", lambda *a, **k: pytest.fail("started"))
    now = [1000.0]
    app.clock = lambda: now[0]
    body = _approve(app)
    now[0] += app.WEB_APPROVAL_S + 1
    with pytest.raises(PermissionError):
        app.handle("web_task", body)
