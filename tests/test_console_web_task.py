"""/web do in the console (D202): a task starts only on an exact "y" to the
description of that one task; /web stop ends it; one at a time."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from ghostcursor.harness import background
from ghostcursor.harness.drive import Result
from ghostcursor.workspace.__main__ import DEFAULT_ACT_DENY, web_command

WS = SimpleNamespace(gateway=object(), active_deny=())


@pytest.mark.parametrize("answer", ["", "n", "yes", "Y please", "sure", "  ", "yy"])
def test_anything_but_y_starts_nothing(monkeypatch, answer):
    monkeypatch.setattr(background, "web_task", lambda *a, **k: pytest.fail("started"))
    said, web = [], {}
    web_command("do example.org find the hours", web, WS, ask=lambda q: answer, say=said.append)
    assert "not started" in said and "task" not in web


def test_y_starts_one_task_with_the_default_deny_list_and_stop_ends_it(monkeypatch):
    seen, release = {}, threading.Event()

    def fake(goal, url, *, stop, deny, **kw):
        seen.update(goal=goal, url=url, deny=deny)
        release.wait(2)
        seen["stopped"] = stop()
        return Result("stopped")

    monkeypatch.setattr(background, "web_task", fake)
    said, web = [], {}
    web_command("do example.org find the hours", web, WS, ask=lambda q: " Y ", say=said.append)
    web_command("do example.org again", web, WS, ask=lambda q: "y", say=said.append)
    assert "a background task is already running; /web stop ends it" in said
    web_command("stop", web, WS, say=said.append)
    release.set()
    web["task"].join(2)
    assert seen == {"goal": "find the hours", "url": "https://example.org", "deny": DEFAULT_ACT_DENY, "stopped": True}
    assert not web["task"].daemon  # quitting waits for the browser to close


def test_usage_is_shown_without_a_goal(monkeypatch):
    monkeypatch.setattr(background, "web_task", lambda *a, **k: pytest.fail("started"))
    said = []
    web_command("do example.org", {}, WS, ask=lambda q: pytest.fail("asked"), say=said.append)
    assert said == ["usage: /web do <address> <what to do there>"]
