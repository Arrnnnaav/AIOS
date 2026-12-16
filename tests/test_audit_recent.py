""""What Orbyn did": the local audit log read back as plain sentences, the
latest first. Built only from the logged fields (which never hold goals,
screen or page text), so the view cannot show more than the log keeps."""

from __future__ import annotations

import json

from ghostcursor import audit


def test_each_kind_of_entry_reads_as_a_sentence():
    said = audit.describe
    assert said({"event": "plan_approved", "steps": 3, "app": "EXCEL.EXE"}) == "You approved a 3-step plan in EXCEL.EXE."
    assert said({"event": "act_step", "via": "harness", "action": "click", "control_type": "Button", "app": "notepad.exe", "outcome": "done"}) == "Orbyn clicked a Button in notepad.exe."
    assert said({"event": "act_step", "via": "browser", "action": "click", "control_type": "link", "outcome": "done"}) == "Orbyn clicked a link in its hidden browser."
    assert said({"event": "act_step", "via": "harness", "action": "type", "control_type": "Edit", "app": "x.exe", "outcome": "refused"}) == "Orbyn was refused typing into an Edit in x.exe."
    assert said({"event": "drive_approved", "max_steps": 8}) == "You approved a task of up to 8 clicks."
    assert said({"event": "egress", "provider": "jev"}) == "A request went to jev."
    assert said({"event": "egress", "provider": "openai", "failure": "timeout"}) == "A request to openai failed (timeout)."
    assert said({"event": "act_run", "completed": 2, "steps": 3, "app": "x.exe"}) == "An approved plan finished 2 of 3 steps in x.exe."


def test_noise_and_unknown_rows_are_left_out_or_said_plainly():
    assert audit.describe({"event": "step_timing", "step": 1}) is None  # numbers for tuning, not news
    assert audit.describe({"event": "mcp_call", "outcome": "done"}) == "A tool ran (done)."
    assert audit.describe({"event": "no_such_event"}) is None
    assert audit.describe("not a row") is None


def test_recent_reads_the_latest_first_and_skips_noise(tmp_path):
    log = tmp_path / "audit.jsonl"
    rows = [
        {"at": 1.0, "event": "drive_approved", "max_steps": 8},
        {"at": 2.0, "event": "step_timing", "step": 1},
        "not json",
        {"at": 3.0, "event": "act_step", "via": "browser", "action": "click", "control_type": "link", "outcome": "done"},
    ]
    log.write_text("\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows), encoding="utf-8")
    assert audit.recent(10, path=log) == [
        {"at": 3.0, "text": "Orbyn clicked a link in its hidden browser."},
        {"at": 1.0, "text": "You approved a task of up to 8 clicks."},
    ]
    assert len(audit.recent(1, path=log)) == 1
    assert audit.recent(5, path=tmp_path / "missing.jsonl") == []


def test_the_app_serves_the_timeline(tmp_path, monkeypatch):
    from ghostcursor.workspace.app import App
    from ghostcursor.workspace.brain import Brain
    from ghostcursor.workspace.session import Workspace
    from tests.test_workspace_app import Gateway

    monkeypatch.setattr(audit, "recent", lambda limit=30, path=None: [{"at": 1.0, "text": "You approved a task of up to 8 clicks."}][:limit])
    app = App("t", make_workspace=lambda: Workspace("t", Gateway(), Brain(tmp_path / "kb.sqlite"), root=tmp_path / "b"))
    try:
        assert app.handle("audit_recent", {}) == {"entries": [{"at": 1.0, "text": "You approved a task of up to 8 clicks."}]}
    finally:
        app.close()


def test_timings_summarises_step_clocks_per_mode(tmp_path):
    """Freefall's "six clocks" / bench, for Orbyn: p50 and p95 of choose,
    act and confirm seconds from the step_timing rows, Teach and Act apart."""

    import json

    log = tmp_path / "audit.jsonl"
    rows = [{"event": "step_timing", "act": True, "step": i, "choose_s": c, "act_s": 0.1, "confirm_s": 0.5} for i, c in enumerate([1.0, 2.0, 3.0, 4.0])]
    rows += [{"event": "step_timing", "act": False, "step": 1, "choose_s": 0.2, "act_s": None, "confirm_s": None}, {"event": "act_step"}, "junk"]
    log.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n", encoding="utf-8")
    got = audit.timings(log)
    assert got["act"]["choose_s"] == {"n": 4, "p50": 2.5, "p95": 4.0}
    assert got["act"]["confirm_s"]["n"] == 4
    assert got["teach"]["choose_s"] == {"n": 1, "p50": 0.2, "p95": 0.2}
    assert got["teach"]["act_s"] == {"n": 0, "p50": None, "p95": None}
