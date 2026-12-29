"""The workspace app (D178): the local page's trust boundary and its actions."""

from __future__ import annotations

import http.client
import json
import threading
import time
from concurrent.futures import CancelledError
from pathlib import Path

import pytest

from ghostcursor.workspace import app as appmod
from ghostcursor.workspace.app import USED_LINK, App, make_server

_ = appmod  # used by the single-instance guard test below
from ghostcursor.workspace.brain import Brain
from ghostcursor.workspace.session import Workspace


class Gateway:
    def complete(self, envelope, system, schema, parse, **kw):
        return parse(json.dumps({"reply": "Sure.", "memories": []}))

    def plan(self, envelope, **kw):
        from ghostcursor.providers.schemas import parse_teach_plan

        return parse_teach_plan(
            json.dumps(
                {
                    "steps": [
                        {
                            "instruction": "Open the Design tab",
                            "expected_change": "chosen_state_changes",
                        }
                    ]
                }
            )
        )


@pytest.fixture
def served(tmp_path):
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=tmp_path / "briefs"
        ),
    )
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield app, server.server_port
    server.shutdown()
    app.close()


def call(
    port,
    path,
    body=None,
    *,
    token="secret-token",
    host=None,
    kind="application/json",
    method="POST",
):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Host": host or f"127.0.0.1:{port}"}
    if method == "POST":
        headers |= {"X-Orbyn-Token": token, "Content-Type": kind}
    data = json.dumps(body or {}).encode() if method == "POST" else None
    conn.request(method, path, body=data, headers=headers)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    return resp.status, payload


def test_ensure_ollama_starts_it_only_when_installed_and_down(monkeypatch):
    import socket

    calls = []
    flags = []
    monkeypatch.setattr(
        appmod.subprocess,
        "Popen",
        lambda *a, **k: (calls.append(a[0]), flags.append(k.get("creationflags"))),
    )

    # already serving -> never spawn
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    monkeypatch.setattr(
        appmod.socket,
        "create_connection",
        lambda *a, **k: srv,  # pretend 11434 is up
    )
    appmod._ensure_ollama()
    assert calls == []
    srv.close()

    # down, and not installed -> never spawn
    def _refuse(*a, **k):
        raise OSError

    monkeypatch.setattr(appmod.socket, "create_connection", _refuse)
    monkeypatch.setattr(appmod, "_find_ollama", lambda: None)
    appmod._ensure_ollama()
    assert calls == []

    # down, and installed -> spawn `ollama serve`
    monkeypatch.setattr(appmod, "_find_ollama", lambda: r"C:\ollama.exe")
    appmod._ensure_ollama()
    assert calls and calls[-1][0].endswith("ollama.exe") and calls[-1][1] == "serve"
    assert flags[-1] == appmod.subprocess.CREATE_NO_WINDOW  # no console pops up


def test_frozen_ollama_launch_does_not_export_bundle_dll_path(monkeypatch):
    import ctypes

    events = []
    monkeypatch.setattr(
        appmod.socket,
        "create_connection",
        lambda *a, **k: (_ for _ in ()).throw(OSError()),
    )
    monkeypatch.setattr(appmod, "_find_ollama", lambda: r"C:\ollama.exe")
    monkeypatch.setattr(appmod.sys, "frozen", True, raising=False)
    monkeypatch.setattr(appmod.sys, "_MEIPASS", r"C:\bundle\_internal", raising=False)
    monkeypatch.setattr(
        ctypes.windll.kernel32, "SetDllDirectoryW", lambda path: events.append(path)
    )
    monkeypatch.setattr(
        appmod.subprocess, "Popen", lambda *a, **kw: events.append("spawn")
    )

    appmod._ensure_ollama()
    assert events == [None, "spawn", r"C:\bundle\_internal"]


def test_version_and_help_flags_do_not_start_a_server(capsys):
    import ghostcursor

    assert appmod.main(["--version"]) == 0
    assert ghostcursor.__version__ in capsys.readouterr().out
    assert appmod.main(["-h"]) == 0  # help prints, no server


def test_window_launch_supports_floating_and_docked_geometry(tmp_path, monkeypatch):
    import win32api
    import win32gui

    edge = tmp_path / "msedge.exe"
    edge.touch()
    launches = []
    moves = []
    monkeypatch.setattr(appmod, "EDGE", edge)
    monkeypatch.setattr(win32api, "GetSystemMetrics", lambda axis: (1920, 1080)[axis])
    monkeypatch.setattr(appmod.subprocess, "Popen", lambda args: launches.append(args))
    windows = iter(({5}, {5, 6}, {5, 6}, {5, 6, 7}))
    monkeypatch.setattr(appmod, "_edge_app_windows", lambda: next(windows))
    monkeypatch.setattr(win32gui, "MoveWindow", lambda *args: moves.append(args))

    appmod.open_window("http://127.0.0.1:1/?t=test")
    assert "--window-size=640,720" in launches[-1]
    assert "--window-position=640,90" in launches[-1]
    assert moves[-1] == (6, 640, 90, 640, 720, True)

    appmod.open_window("http://127.0.0.1:1/?t=test", docked=True)
    assert "--window-size=460,860" in launches[-1]
    assert "--window-position=1444,24" in launches[-1]
    assert moves[-1] == (7, 1444, 24, 460, 860, True)

    monkeypatch.setattr(
        appmod,
        "_edge_app_windows",
        lambda: {5} if not launches or len(launches) == 2 else {5, 8, 9},
    )
    appmod.open_window("http://127.0.0.1:1/?t=test")
    assert len(moves) == 2  # two concurrent new windows: move neither


def test_second_default_launch_keeps_existing_island_instead_of_opening_full_window(
    monkeypatch,
):
    import win32gui
    from ghostcursor.workspace.island import SHOW_MESSAGE

    opened = []
    monkeypatch.setattr(
        appmod, "_live_instance_url", lambda: "http://127.0.0.1:1234/?t=local"
    )
    monkeypatch.setattr(win32gui, "FindWindow", lambda name, title: 42)
    revealed = []
    monkeypatch.setattr(win32gui, "PostMessage", lambda *args: revealed.append(args))
    monkeypatch.setattr(
        appmod, "open_window", lambda url, **kw: opened.append((url, kw))
    )
    assert appmod.main([]) == 0
    assert opened == []
    assert revealed == [(42, SHOW_MESSAGE, 0, 0)]
    assert appmod.main(["--window"]) == 0
    assert opened == [("http://127.0.0.1:1234/?t=local", {"docked": False})]


def _wait_for_job(app, state):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if app.state()["jobs"][0]["state"] == state:
            return app.state()["jobs"][0]
        time.sleep(0.01)
    pytest.fail(f"background job did not reach {state}")


def test_background_research_finishes_and_keeps_a_local_result(served):
    app, port = served
    started, release = threading.Event(), threading.Event()

    def research(question, *, cancelled, record):
        assert record is False
        started.set()
        assert release.wait(2)
        assert not cancelled()
        return "Cited result [1]"

    app.ws.research = research
    status, payload = call(port, "/api/job_start", {"question": "Find a source"})
    assert status == 200 and len(json.loads(payload)["id"]) == 16
    assert started.wait(1)
    assert app.state()["jobs"][0]["state"] == "running"
    assert call(port, "/api/job_start", {"question": "Another task"})[0] == 400
    assert len(app.state()["jobs"]) == 1
    release.set()
    job = _wait_for_job(app, "finished")
    assert job["answer"] == "Cited result [1]"
    assert "Find a source" in app.job_path.read_text(encoding="utf-8")
    assert call(port, "/api/job_delete", {"id": job["id"]})[0] == 200
    assert app.state()["jobs"] == []


def test_kept_research_result_survives_inbox_trim_and_restart(tmp_path):
    from ghostcursor.brief import brief_path

    root = tmp_path / "briefs"
    path = brief_path(root, "trip").with_suffix(".jobs.json")
    path.parent.mkdir(parents=True)
    old = {
        "id": "0000000000000000",
        "question": "Keep this",
        "answer": "Cited result",
        "state": "finished",
        "created": 1,
        "ended": 2,
        "routine": "",
    }
    path.write_text(json.dumps([old]), encoding="utf-8")  # pre-pin inbox schema
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    app = App("trip", make_workspace=make)
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert app.state()["jobs"][0]["pinned"] is False
        assert app.state()["jobs"][0]["archived"] is False
        assert (
            call(server.server_port, "/api/job_pin", {"id": old["id"], "pinned": True})[
                0
            ]
            == 200
        )
        assert (
            call(
                server.server_port,
                "/api/job_archive",
                {"id": old["id"], "archived": True},
            )[0]
            == 200
        )
        with app._job_lock:
            for i in range(1, 20):
                app.background_jobs.append(
                    {
                        **old,
                        "id": f"{i:016x}",
                        "question": f"Question {i}",
                        "pinned": False,
                        "archived": False,
                    }
                )
            app._save_background_jobs()
        app.ws.research = lambda *_args, **_kw: "New result"
        new_id = app.start_research_job("New question")
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if any(
                row["id"] == new_id and row["state"] == "finished"
                for row in app.state()["jobs"]
            ):
                break
            time.sleep(0.01)
        jobs = app.state()["jobs"]
        assert len(jobs) == 20 and jobs[0]["id"] == old["id"] and jobs[0]["pinned"]
        assert "0000000000000001" not in {row["id"] for row in jobs}
        assert new_id in {row["id"] for row in jobs}
    finally:
        server.shutdown()
        app.close()
    reopened = App("trip", make_workspace=make)
    try:
        assert reopened.state()["jobs"][0]["id"] == old["id"]
        assert reopened.state()["jobs"][0]["pinned"] is True
        assert reopened.state()["jobs"][0]["archived"] is True
        reopened.handle("job_archive", {"id": old["id"], "archived": False})
        assert reopened.state()["jobs"][0]["archived"] is False
    finally:
        reopened.close()


def test_keep_result_is_bounded_and_rejects_invalid_or_unsaved_changes(
    served, monkeypatch
):
    app, port = served
    with app._job_lock:
        for i in range(6):
            app.background_jobs.append(
                {
                    "id": f"{i:016x}",
                    "question": f"Question {i}",
                    "answer": "Result",
                    "state": "finished",
                    "created": i,
                    "ended": i + 1,
                    "routine": "",
                    "pinned": False,
                    "archived": False,
                }
            )
        app._save_background_jobs()
    for i in range(5):
        assert call(port, "/api/job_pin", {"id": f"{i:016x}", "pinned": True})[0] == 200
    assert (
        call(port, "/api/job_pin", {"id": "0000000000000005", "pinned": True})[0] == 400
    )
    assert (
        call(port, "/api/job_pin", {"id": "0000000000000005", "pinned": "yes"})[0]
        == 400
    )
    assert sum(job["pinned"] for job in app.state()["jobs"]) == 5

    def failed_save():
        app.job_path = None

    monkeypatch.setattr(app, "_save_background_jobs", failed_save)
    assert (
        call(port, "/api/job_pin", {"id": "0000000000000000", "pinned": False})[0]
        == 400
    )
    assert (
        next(job for job in app.state()["jobs"] if job["id"] == "0000000000000000")[
            "pinned"
        ]
        is True
    )


def test_archive_requires_finished_result_and_rolls_back_failed_save(
    served, monkeypatch
):
    app, port = served
    with app._job_lock:
        app.background_jobs.extend(
            [
                {
                    "id": f"{i:016x}",
                    "question": f"Question {i}",
                    "answer": "Result" if i == 0 else "",
                    "state": "finished" if i == 0 else "running",
                    "created": i,
                    "ended": i + 1,
                    "routine": "",
                    "pinned": False,
                    "archived": False,
                }
                for i in range(2)
            ]
        )
        app._save_background_jobs()
    assert (
        call(port, "/api/job_archive", {"id": "0000000000000000", "archived": "yes"})[0]
        == 400
    )
    assert (
        call(port, "/api/job_archive", {"id": "0000000000000001", "archived": True})[0]
        == 400
    )
    assert (
        call(port, "/api/job_archive", {"id": "0000000000000000", "archived": True})[0]
        == 200
    )
    assert (
        next(job for job in app.state()["jobs"] if job["id"] == "0000000000000000")[
            "archived"
        ]
        is True
    )

    def failed_save():
        app.job_path = None

    monkeypatch.setattr(app, "_save_background_jobs", failed_save)
    assert (
        call(port, "/api/job_archive", {"id": "0000000000000000", "archived": False})[0]
        == 400
    )
    assert (
        next(job for job in app.state()["jobs"] if job["id"] == "0000000000000000")[
            "archived"
        ]
        is True
    )


def test_background_stop_and_secret_scrub_before_research(served):
    app, port = served
    started, release = threading.Event(), threading.Event()
    seen = []

    def research(question, *, cancelled, record):
        assert record is False
        seen.append(question)
        started.set()
        assert release.wait(2)
        if cancelled():
            raise CancelledError()
        return "should not be kept"

    app.ws.research = research
    secret = "sk-abcdefghijklmnop"
    status, payload = call(port, "/api/job_start", {"question": "Check " + secret})
    assert status == 200 and started.wait(1)
    jid = json.loads(payload)["id"]
    assert secret not in seen[0]
    assert secret not in app.job_path.read_text(encoding="utf-8")
    assert call(port, "/api/job_cancel", {"id": "wrong"})[0] == 400
    assert call(port, "/api/job_cancel", {"id": jid})[0] == 200
    release.set()
    job = _wait_for_job(app, "stopped")
    assert job["answer"] == ""
    assert secret not in app.job_path.read_text(encoding="utf-8")


def test_background_answer_is_scrubbed_and_never_enters_brief(served, monkeypatch):
    from types import SimpleNamespace
    from ghostcursor.brief import brief_path
    from ghostcursor.workspace import session

    app, port = served
    secret = "sk-abcdefghijklmnop"
    seen = []

    def fake_research(question, gateway, **kw):
        seen.append(kw)
        return object(), SimpleNamespace(privacy="local test")

    monkeypatch.setattr(session, "research", fake_research)
    monkeypatch.setattr(session, "render", lambda graph: "Result " + secret)
    status, _ = call(port, "/api/job_start", {"question": "Safe question"})
    assert status == 200
    job = _wait_for_job(app, "finished")
    assert secret not in job["answer"]
    assert secret not in app.job_path.read_text(encoding="utf-8")
    assert not brief_path(app.ws.root, app.ws.topic).exists()
    assert app.ws.research_graphs == []
    assert seen[0]["save_trace"] is False


def test_stale_background_job_becomes_interrupted(tmp_path):
    root = tmp_path / "briefs"
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    app = App("trip", make_workspace=make, clock=lambda: 100)
    path = app.job_path
    app.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            [
                {
                    "id": "0123456789abcdef",
                    "question": "Old question",
                    "answer": "",
                    "state": "running",
                    "created": 10,
                    "ended": None,
                    "routine": "",
                }
            ]
        ),
        encoding="utf-8",
    )
    reopened = App("trip", make_workspace=make, clock=lambda: 100)
    try:
        assert reopened.state()["jobs"][0]["state"] == "interrupted"
        assert reopened.state()["jobs"][0]["ended"] == 100
        assert json.loads(path.read_text(encoding="utf-8"))[0]["state"] == "interrupted"
    finally:
        reopened.close()


def test_malformed_job_inbox_stays_untouched(tmp_path):
    root = tmp_path / "briefs"
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    first = App("trip", make_workspace=make)
    path = first.job_path
    first.close()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[{"id":"bad","question":"x"}]', encoding="utf-8")
    reopened = App("trip", make_workspace=make)
    try:
        assert reopened.state()["jobs"] == []
        assert reopened.job_path is None
        assert path.read_text(encoding="utf-8") == '[{"id":"bad","question":"x"}]'
    finally:
        reopened.close()


def test_routine_runs_once_after_sleep_and_can_pause_resume_delete(served):
    app, port = served
    now = [100.0]
    app.clock = lambda: now[0]
    seen = []
    app.ws.research = lambda question, *, cancelled, record: (
        seen.append(question) or "Cited answer [1]"
    )
    secret = "sk-abcdefghijklmnop"
    status, payload = call(
        port,
        "/api/routine_create",
        {"question": "Check " + secret, "cadence": "hourly"},
    )
    assert status == 200
    rid = json.loads(payload)["id"]
    assert app.has_enabled_routines()
    assert secret not in app.routine_path.read_text(encoding="utf-8")
    app.tick_routines()
    assert not seen
    now[0] += 3600 * 10  # missed intervals coalesce into one due run
    app.tick_routines()
    _wait_for_job(app, "finished")
    assert len(seen) == 1 and secret not in seen[0]
    app.tick_routines()
    assert len(seen) == 1
    assert app.state()["routines"][0]["next_due"] == now[0] + 3600
    assert call(port, "/api/routine_pause", {"id": rid})[0] == 200
    assert not app.has_enabled_routines()
    now[0] += 3600 * 10
    app.tick_routines()
    assert len(seen) == 1
    assert call(port, "/api/routine_resume", {"id": rid})[0] == 200
    assert app.state()["routines"][0]["next_due"] == now[0] + 3600
    assert call(port, "/api/routine_delete", {"id": rid})[0] == 200
    assert not app.has_enabled_routines()
    assert app.state()["routines"] == []


def test_routine_reruns_report_only_new_claims(served):
    assert appmod.new_claims(
        "- Price fell [s2]\n- Office opens (partial) [s1][s3]\nSources:\n  [s1] x",
        "- price fell [s1]\nSources:",
    ) == ["Office opens (partial)"]
    assert appmod.new_claims("- Revenue grows", "") == [
        "Revenue grows"
    ]  # trailing s kept
    # Seen live on 28 Oct: the model reworded an unchanged fact between runs.
    assert (
        appmod.new_claims(
            "- As of October 2026, the latest stable Python 3 release is Python 3.15.0, released on October 9, 2026. [s1]",
            "- The latest stable Python 3 release is Python 3.15.0, released on October 9, 2026, "
            "according to the provided passages covering October 2026. [s1][s5]",
        )
        == []
    )
    assert appmod.new_claims(
        "- Price fell to 12 dollars", "- Price fell to 10 dollars"
    ) == ["Price fell to 12 dollars"]
    app, port = served
    now = [100.0]
    app.clock = lambda: now[0]
    answers = iter(["- Old fact [s1]", "- Old fact [s2]\n- New fact [s1]"])
    app.ws.research = lambda question, *, cancelled, record: next(answers)
    call(port, "/api/routine_create", {"question": "Watch", "cadence": "hourly"})
    for _ in range(2):
        now[0] += 3600
        app.tick_routines()
        _wait_for_job(app, "finished")
        while app.busy:
            time.sleep(0.01)
    first, second = sorted(app.state()["jobs"], key=lambda j: j["ended"])
    assert "new_claims" not in first  # nothing to compare against
    assert second["new_claims"] == ["New fact"]
    assert "new_claims" not in json.loads(app.job_path.read_text(encoding="utf-8"))[1]


def test_routines_survive_restart_and_malformed_file_is_preserved(tmp_path):
    root = tmp_path / "briefs"
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    first = App("trip", make_workspace=make, clock=lambda: 100)
    first.handle("routine_create", {"question": "Find updates", "cadence": "daily"})
    path = first.routine_path
    first.close()
    second = App("trip", make_workspace=make, clock=lambda: 200)
    try:
        assert second.has_enabled_routines()
        assert second.state()["routines"][0]["next_due"] == 100 + 86400
    finally:
        second.close()
    path.write_text('{"invalid":true}', encoding="utf-8")
    third = App("trip", make_workspace=make)
    try:
        assert third.routine_path is None
        assert third.state()["routines"] == []
        assert path.read_text(encoding="utf-8") == '{"invalid":true}'
    finally:
        third.close()


def test_quit_during_due_tick_cannot_start_research(served):
    app, port = served
    now = [100.0]
    app.clock = lambda: now[0]
    rid = app.handle(
        "routine_create", {"question": "Find updates", "cadence": "hourly"}
    )["id"]
    assert rid
    now[0] = 3700.0
    entered, release = threading.Event(), threading.Event()

    def blocked_clock():
        entered.set()
        assert release.wait(2)
        return now[0]

    app.clock = blocked_clock
    called = []
    app.ws.research = lambda *a, **kw: called.append(a)
    tick = threading.Thread(target=app.tick_routines)
    tick.start()
    assert entered.wait(1)  # after the outer quit check
    assert call(port, "/api/quit")[0] == 200
    release.set()
    tick.join(2)
    assert not tick.is_alive()
    assert called == []
    assert app.quit_requested.is_set()


def test_due_time_is_durable_before_scheduled_job_starts(tmp_path):
    root = tmp_path / "briefs"
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    now = [100.0]
    app = App("trip", make_workspace=make, clock=lambda: now[0])
    app.handle("routine_create", {"question": "Find updates", "cadence": "hourly"})
    now[0] = 3700.0

    def crash_window(*args, **kwargs):
        assert (
            json.loads(app.routine_path.read_text(encoding="utf-8"))[0]["next_due"]
            == 7300.0
        )
        raise RuntimeError("simulated process death before work starts")

    app.start_research_job = crash_window
    try:
        with pytest.raises(RuntimeError, match="simulated process death"):
            app.tick_routines()
    finally:
        app.close()
    reopened = App("trip", make_workspace=make, clock=lambda: now[0])
    try:
        calls = []
        reopened.start_research_job = lambda *a, **kw: calls.append(a)
        reopened.tick_routines()
        assert calls == []  # no automatic retry of the same occurrence
    finally:
        reopened.close()


def test_missed_routine_after_downtime_replays_once(tmp_path):
    root = tmp_path / "briefs"
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    now = [100.0]
    first = App("trip", make_workspace=make, clock=lambda: now[0])
    first.handle("routine_create", {"question": "Find updates", "cadence": "hourly"})
    first.close()

    now[0] += 10 * 3600  # PC was unavailable across ten due times
    resumed = App("trip", make_workspace=make, clock=lambda: now[0])
    calls = []
    resumed.ws.research = lambda question, *, cancelled, record: (
        calls.append(question) or "Cited answer [1]"
    )
    try:
        resumed.tick_routines()
        assert (
            _wait_for_job(resumed, "finished")["routine"] == resumed.routines[0]["id"]
        )
        assert calls == ["Find updates"]
        assert resumed.routines[0]["next_due"] == now[0] + 3600
    finally:
        resumed.close()

    reopened = App("trip", make_workspace=make, clock=lambda: now[0])
    try:
        reopened.ws.research = lambda *a, **kw: calls.append("unexpected")
        reopened.tick_routines()
        assert calls == ["Find updates"]
        assert reopened.state()["jobs"][0]["state"] == "finished"
    finally:
        reopened.close()


def test_failed_schedule_save_prevents_unattended_run(served, monkeypatch):
    app, _ = served
    now = [100.0]
    app.clock = lambda: now[0]
    app.handle("routine_create", {"question": "Find updates", "cadence": "hourly"})
    now[0] = 3700.0
    monkeypatch.setattr(app, "_save_routines", lambda: False)
    called = []
    app.start_research_job = lambda *a, **kw: called.append(a)
    app.tick_routines()
    assert called == []
    assert not app.has_enabled_routines()


def test_single_instance_guard_detects_a_live_instance_only(tmp_path, monkeypatch):
    """Double-clicking Orbyn while it runs must re-open its window, not start a
    second server behind a locked Edge profile (which showed nothing). The guard
    reports a live instance only when its port actually accepts a connection."""

    import socket

    lock = tmp_path / "app.lock"
    monkeypatch.setattr(appmod, "_lock_path", lambda: lock)

    assert appmod._live_instance_url() is None  # no lock yet
    lock.write_text("http://127.0.0.1:1/?t=x", encoding="utf-8")  # nobody on port 1
    assert appmod._live_instance_url() is None  # stale lock -> fresh start

    # Another program now owns the old port: it answers, but it is not Orbyn.
    import http.server

    class Other(http.server.BaseHTTPRequestHandler):
        reply = b"[]"

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))  # unread, it resets
            self.send_response(200)
            self.end_headers()
            self.wfile.write(self.reply)

        def log_message(self, *_):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/?t=tok"
    lock.write_text(url, encoding="utf-8")
    try:
        assert appmod._live_instance_url() is None
        Other.reply = b"not json"
        assert appmod._live_instance_url() is None
        Other.reply = b'{"busy": ""}'
        assert appmod._live_instance_url() == url  # live -> re-open this one
    finally:
        srv.shutdown()
        srv.server_close()

    # A program that never answers must not block the start either.
    raw = socket.socket()
    raw.bind(("127.0.0.1", 0))
    raw.listen(1)
    try:
        lock.write_text(f"http://127.0.0.1:{raw.getsockname()[1]}/?t=x", encoding="utf-8")
        assert appmod._live_instance_url() is None
    finally:
        raw.close()

    appmod._write_lock("http://127.0.0.1:9/?t=z")
    assert lock.read_text(encoding="utf-8").startswith("http://127.0.0.1:")
    appmod._clear_lock()
    assert not lock.exists()


def test_page_needs_the_token_and_carries_it(served):
    _, port = served
    assert call(port, "/", method="GET")[0] == 404
    assert call(port, "/?t=wrong", method="GET")[0] == 404
    status, page = call(port, "/?t=secret-token", method="GET")
    assert status == 200 and b'"secret-token"' in page and b"__TOKEN__" not in page


@pytest.mark.parametrize(
    "kw",
    [
        {"token": "wrong"},
        {"token": ""},
        {"host": "evil.example:80"},  # DNS rebinding
        {"host": "localhost:1"},
        {"kind": "text/plain"},  # a cross-site form or simple request
    ],
)
def test_api_refuses_requests_that_are_not_the_page(served, kw):
    _, port = served
    assert call(port, "/api/state", **kw)[0] == 403


def test_discuss_plan_and_edit_reach_the_brief(served):
    app, port = served
    status, body = call(port, "/api/say", {"text": "Make my slides look modern"})
    assert status == 200 and json.loads(body)["reply"] == "Sure."
    assert call(port, "/api/plan")[0] == 200
    assert (
        call(port, "/api/plan_edit", {"verb": "add", "args": ["Pick a theme"]})[0]
        == 200
    )
    state = json.loads(call(port, "/api/state")[1])
    assert state["goal"] == "Make my slides look modern"
    assert state["plan"] == {
        "revision": 2,
        "steps": ["Open the Design tab", "Pick a theme"],
    }
    assert [t["speaker"] for t in state["turns"]][:2] == ["user", "assistant"]


def test_act_needs_a_plan_and_unknown_actions_fail(served):
    _, port = served
    status, body = call(port, "/api/act", {"step": 1, "windows": [0]})
    assert status == 400  # no plan / no window: nothing acts
    assert call(port, "/api/nope")[0] == 400
    # A malformed step is refused the same way, for Teach and for Act.
    for bad in ("", None, True, [1], 1.5, 10**30, 0, -1):
        for action in ("act", "teach"):
            status, _ = call(port, f"/api/{action}", {"step": bad, "windows": [0]})
            assert status == 400, (action, bad)


def test_the_private_details_switch_adds_to_policy_and_never_lowers_it(
    served, monkeypatch, tmp_path
):
    from ghostcursor import policy, settings

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    _, port = served

    def state():
        got = json.loads(call(port, "/api/state")[1])
        return got["redact"], got["redact_forced"]

    assert state() == (True, False)  # on by default
    assert call(port, "/api/redact_egress", {"on": False})[0] == 200
    assert not settings.redact_egress() and state() == (False, False)
    assert call(port, "/api/redact_egress", {"on": 0})[0] == 200  # not false: on
    assert settings.redact_egress() and state() == (True, False)
    monkeypatch.setattr(policy, "redact_egress", lambda: True)
    call(port, "/api/redact_egress", {"on": False})
    assert state() == (True, True)  # the organisation's on survives the switch


def test_the_receipt_lists_requests_newest_first_without_content(served, tmp_path):
    app, port = served
    log = tmp_path / "requests.jsonl"
    app.ws.gateway.log_path = log
    assert json.loads(call(port, "/api/egress_log")[1]) == {"requests": []}
    rows = [
        {"at": "soon", "provider": "ollama", "model": "o", "scrubbed": False},
        {"at": 1.0, "provider": "jev", "model": "j", "failure": None, "images": 1},
        {"at": 2.0, "provider": "openrouter", "model": "m", "failure": "unavailable",
         "images": 0, "hidden": 3, "scrubbed": True, "request_sha256": "abc",
         "goal": "never shown"},
    ]
    log.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\nnot json\n[1]\n", encoding="utf-8"
    )
    got = json.loads(call(port, "/api/egress_log")[1])["requests"]
    assert got == [
        {"at": 2.0, "local": False, "scrubbed": True, "provider": "openrouter",
         "model": "m", "failed": True, "images": 0, "hidden": 3},
        {"at": 1.0, "local": False, "scrubbed": None, "provider": "jev",
         "model": "j", "failed": False, "images": 1, "hidden": None},
        {"at": None, "local": True, "scrubbed": False, "provider": "ollama",
         "model": "o", "failed": False, "images": 0, "hidden": None},
    ]


def test_read_link_takes_only_a_plain_https_address(served, monkeypatch):
    from ghostcursor.workspace import research

    asked = []
    monkeypatch.setattr(
        research, "read_page", lambda url: asked.append(url) or "page text"
    )
    _, port = served
    for bad in (
        None,
        7,
        "",
        "http://example.com/",
        "file:///c:/secret.txt",
        "https://example.com/a b",
        "https://example.com/" + "a" * 2000,
        "https://example.com/?key=sk-proj-" + "a" * 40,
    ):
        assert call(port, "/api/read_link", {"url": bad})[0] == 400, bad
    assert asked == []  # nothing was fetched for any of them
    status, body = call(port, "/api/read_link", {"url": "https://example.com/post"})
    assert status == 200 and json.loads(body) == {
        "name": "example.com",
        "material": "page text",
        "link": True,
    }
    assert asked == ["https://example.com/post"]


def test_true_is_not_memory_number_one(served):
    app, port = served
    brain = app.ws.brain  # its connection belongs to the worker thread

    def store():
        with brain._db:
            return brain._insert(
                "preference", "I prefer short answers", "user_stated", 0.9, "durable", ""
            )

    assert app.jobs.submit(store).result() == 1
    assert call(port, "/api/brain", {"verb": "forget", "id": True})[0] == 400
    assert app.jobs.submit(lambda: brain.get(1)).result() is not None


def test_a_busy_workspace_refuses_new_work_but_takes_signals(served):
    app, port = served
    app.busy = "Guiding"
    assert call(port, "/api/say", {"text": "hi"})[0] == 400
    assert call(port, "/api/signal")[0] == 200 and app.signal.is_set()
    assert call(port, "/api/stop")[0] == 200 and app.stop.is_set()
    app.busy = ""


def test_recent_work_persists_only_generic_labels_and_recovers_interrupted(tmp_path):
    root = tmp_path / "briefs"

    def make_workspace():
        return Workspace("trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root)

    app = App("trip", make_workspace=make_workspace)
    try:
        assert app.run("Researching", lambda: "answer") == "answer"
        assert app.run("private goal text", lambda: None) is None

        def fail():
            raise ValueError("private error text")

        with pytest.raises(ValueError):
            app.run("Planning", fail)
        assert [(r["label"], r["state"]) for r in app.state()["activity"]] == [
            ("Planning", "failed"),
            ("Work", "finished"),
            ("Researching", "finished"),
        ]
    finally:
        app.close()

    path = root / "trip.activity.json"
    assert "private" not in path.read_text(encoding="utf-8")
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows.append({"label": "Guiding", "state": "running"})
    path.write_text(json.dumps(rows), encoding="utf-8")
    reopened = App("trip", make_workspace=make_workspace)
    try:
        assert reopened.state()["activity"][0] == {
            "label": "Guiding",
            "state": "interrupted",
        }
    finally:
        reopened.close()


def test_file_question_is_one_off_and_keeps_material_out_of_history(served):
    app, port = served
    status, payload = call(
        port, "/api/ask_file", {"text": "Where?", "material": "Private file: east"}
    )
    assert status == 200
    assert json.loads(payload) == {"answer": "Sure.", "sent": "Private file: east"}
    assert app.ws.turns == ()
    saved = app.activity_path.read_text(encoding="utf-8")
    assert "Private file" not in saved and "Where?" not in saved
    assert json.loads(saved)[-1] == {"label": "Asking file", "state": "finished"}

    for material in (["wrong type"], "x" * 100_001, "\0binary"):
        status, _ = call(
            port, "/api/ask_file", {"text": "Where?", "material": material}
        )
        assert status == 400
    status, _ = call(
        port, "/api/ask_file", {"text": ["wrong type"], "material": "text"}
    )
    assert status == 400


def test_saved_result_follow_up_uses_server_selected_bounded_answer(served):
    app, port = served
    jid = "0000000000000000"
    with app._job_lock:
        app.background_jobs.append(
            {
                "id": jid,
                "question": "Original question",
                "answer": "A" * 8000 + "TRAILING",
                "state": "finished",
                "created": 1,
                "ended": 2,
                "routine": "",
                "pinned": False,
                "archived": False,
            }
        )
        app.background_jobs.append(
            {
                "id": "0000000000000001",
                "question": "Running",
                "answer": "Premature answer",
                "state": "running",
                "created": 3,
                "ended": None,
                "routine": "",
                "pinned": False,
                "archived": False,
            }
        )
        app._save_background_jobs()
    seen = []
    app.ws.ask = lambda question, material, *, cancelled: (
        seen.append((question, material, cancelled())),
        "Grounded reply",
    )[1]
    status, payload = call(
        port, "/api/job_ask", {"id": jid, "text": "What?", "material": "injected"}
    )
    assert status == 200 and json.loads(payload) == {
        "answer": "Grounded reply",
        "sent": "",
    }
    assert seen == [
        ("What?", "A" * 8000 + "TRAILING", False)
    ]  # ws.ask bounds what is sent
    assert app.ws.turns == ()
    saved = app.job_path.read_text(encoding="utf-8")
    assert "What?" not in saved and "Grounded reply" not in saved
    assert (
        call(port, "/api/job_ask", {"id": "ffffffffffffffff", "text": "What?"})[0]
        == 400
    )
    assert (
        call(port, "/api/job_ask", {"id": "0000000000000001", "text": "What?"})[0]
        == 400
    )
    assert call(port, "/api/job_ask", {"id": jid, "text": ""})[0] == 400
    assert call(port, "/api/job_ask", {"id": jid, "text": "x" * 501})[0] == 400
    assert call(port, "/api/job_ask", {"id": jid, "text": "x\0y"})[0] == 400


def test_stop_reaches_file_question_provider_in_order(tmp_path):
    seen = []

    class StopGateway(Gateway):
        def complete(self, envelope, system, schema, parse, **kw):
            seen.append(kw["cancelled"]())
            app.handle("stop", {})
            seen.append(kw["cancelled"]())
            return super().complete(envelope, system, schema, parse, **kw)

    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            StopGateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
        ),
    )
    try:
        assert app.handle("ask_file", {"text": "Where?", "material": "a file"}) == {
            "answer": "Sure.",
            "sent": "a file",
        }
        assert seen == [False, True]
        assert app.activity[-1] == {"label": "Asking file", "state": "stopped"}
    finally:
        app.close()


def test_invalid_recent_work_file_is_not_overwritten(tmp_path):
    root = tmp_path / "briefs"
    root.mkdir()
    path = root / "trip.activity.json"
    path.write_text('{"not": "a list"}', encoding="utf-8")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
        ),
    )
    try:
        app.run("Researching", lambda: None)
        assert app.state()["activity"][0]["state"] == "finished"
        assert path.read_text(encoding="utf-8") == '{"not": "a list"}'
    finally:
        app.close()


def test_recent_work_save_does_not_overwrite_neighboring_files(tmp_path):
    root = tmp_path / "briefs"
    root.mkdir()
    neighbors = [
        root / "trip.tmp",
        root / "trip.activity.tmp",
        root / "trip.activity.json.tmp",
    ]
    for path in neighbors:
        path.write_text("keep", encoding="utf-8")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
        ),
    )
    try:
        app.run("Researching", lambda: None)
        assert all(path.read_text(encoding="utf-8") == "keep" for path in neighbors)
    finally:
        app.close()


def test_deeply_nested_recent_work_file_does_not_block_startup(tmp_path):
    root = tmp_path / "briefs"
    root.mkdir()
    path = root / "trip.activity.json"
    text = "[" * 20000 + "]" * 20000
    path.write_text(text, encoding="utf-8")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
        ),
    )
    try:
        assert app.state()["activity"] == []
        assert path.read_text(encoding="utf-8") == text
    finally:
        app.close()


def test_the_page_names_windows_by_number_only(served):
    app, port = served

    class W:
        def __init__(self, hwnd, title):
            self.hwnd, self.executable, self.title = hwnd, "POWERPNT.EXE", title

    app.windows = [W(4242, "Deck"), W(77, "Other")]
    assert app.hwnds([1]) == [77]
    with pytest.raises(ValueError):
        app.hwnds([5, -1, "0"])


def test_brain_erase_needs_confirmation(served):
    app, port = served
    assert call(port, "/api/brain", {"verb": "erase"})[0] == 400
    assert call(port, "/api/brain", {"verb": "erase", "confirm": "yes"})[0] == 200


def test_a_second_job_is_refused_while_one_holds_the_worker(served):
    app, port = served
    app._claim.acquire()
    try:
        status, body = call(port, "/api/say", {"text": "hi"})
        assert status == 400 and "busy" in json.loads(body)["error"]
    finally:
        app._claim.release()
    assert call(port, "/api/say", {"text": "hi"})[0] == 200


def test_a_malformed_length_is_refused(served):
    _, port = served
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.putrequest("POST", "/api/state", skip_host=True)
    for k, v in {
        "Host": f"127.0.0.1:{port}",
        "X-Orbyn-Token": "secret-token",
        "Content-Type": "application/json",
        "Content-Length": "abc",
    }.items():
        conn.putheader(k, v)
    conn.endheaders()
    assert conn.getresponse().status == 403
    conn.close()


def test_the_picture_switch_is_the_users_and_starts_off(served):
    _, port = served
    assert json.loads(call(port, "/api/state")[1])["vision"] is False
    assert call(port, "/api/vision", {"on": True})[0] == 200
    assert json.loads(call(port, "/api/state")[1])["vision"] is True
    assert call(port, "/api/vision", {"on": "yes"})[0] == 200
    assert json.loads(call(port, "/api/state")[1])["vision"] is False


def test_ideate_then_plan_the_chosen_approach(tmp_path):
    from tests.test_workspace_ideate import IdeaGateway

    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip", IdeaGateway(), Brain(tmp_path / "kb.sqlite"), root=tmp_path / "b"
        ),
    )
    app.handle("say", {"text": "Plan a trip deck"})
    app.handle("ideate", {})
    state = app.state()
    assert [i["title"] for i in state["ideas"]] == ["Reuse last deck", "Fresh template"]
    app.handle("plan", {"idea": 2})
    assert app.state()["plan"]["revision"] == 1 and app.state()["plan_memories"] == []
    with pytest.raises(ValueError):
        app.handle("plan", {"idea": 9})
    app.close()


def test_company_brain_review_panel_actions(tmp_path):
    """The GUI Brain actions: list, review/approve/retire, conflicts -- the
    same owner-governed lifecycle as the console, over HTTP."""

    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        a = kb.add_candidate("DB is encrypted at rest.", source="s", scope="default")
        b = kb.add_candidate(
            "DB is not encrypted at rest.", source="t", scope="default"
        )

        facts = json.loads(call(port, "/api/know_list")[1])["facts"]
        assert {f["status"] for f in facts} == {"candidate"}  # nothing usable yet

        status, body = call(port, "/api/know_review", {"fid": a.fid})
        assert status == 200 and json.loads(body)["status"] == "reviewed"
        call(port, "/api/know_review", {"fid": b.fid})
        call(port, "/api/know_approve", {"fid": a.fid})

        conflicts = json.loads(call(port, "/api/know_conflicts")[1])["conflicts"]
        assert len(conflicts) == 1
        assert {conflicts[0]["a"]["fid"], conflicts[0]["b"]["fid"]} == {a.fid, b.fid}

        call(port, "/api/know_retire", {"fid": b.fid})
        states = {
            f["fid"]: f["status"]
            for f in json.loads(call(port, "/api/know_list")[1])["facts"]
        }
        assert states[a.fid] == "approved" and states[b.fid] == "retired"
        # Retiring one side clears the conflict -- the inline Retire loop closes.
        assert json.loads(call(port, "/api/know_conflicts")[1])["conflicts"] == []
        assert call(port, "/api/know_review", {"fid": 999})[0] == 400  # no such fact
        # A malformed id is a plain refusal, never a server error.
        for bad in ([1], {"a": 1}, 1.5, True, 10**30, "abc"):
            for action, key in (("know_review", "fid"), ("know_review_edge", "eid")):
                assert call(port, f"/api/{action}", {key: bad})[0] == 400, (action, bad)
    finally:
        server.shutdown()
        app.close()
        kb.close()


@pytest.mark.interactive
def test_chat_plan_and_brain_views_keep_a_clear_next_action(served):
    playwright = pytest.importorskip("playwright.sync_api")
    app, port = served
    assert app.state()["company_brain_available"] is False
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 500, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#chat")
            page.get_by_role(
                "heading", name="What do you want to do?"
            ).wait_for()
            assert page.get_by_role("tab").count() == 0  # the chat is the one main view
            page.get_by_role("button", name="History").click()
            page.get_by_role("button", name="Back to chat").click()
            assert page.get_by_role("region", name="Chat").is_visible()
            assert (
                page.evaluate("document.activeElement.getAttribute('aria-label')")
                == "Message"
            )
            page.get_by_role("button", name="Settings").click()
            sections = page.get_by_role("group", name="Settings sections")
            assert (
                sections.get_by_role("button", name="Memory").get_attribute(
                    "aria-pressed"
                )
                == "true"
            )
            # No Company Brain here: its section is not shown at all.
            assert sections.get_by_role("button", name="Company").count() == 0
            assert page.locator("footer").is_hidden()  # no message box on Settings
            sections.get_by_role("button", name="Setup").click()
            page.get_by_text("Privacy", exact=True).click()  # each group is folded
            page.get_by_text("see a picture of the windows you guide", exact=False).wait_for()
            assert (
                page.locator("#tab-brain").get_by_text("[object Object]").count() == 0
            )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        finally:
            edge.close()


@pytest.mark.interactive
def test_typing_then_do_it_shows_the_steps_and_starts_in_the_shown_window(served, monkeypatch):
    """Do it only drafts; the card's own button starts, in the window the card
    shows, and a window that has gone starts nothing (D214)."""

    playwright = pytest.importorskip("playwright.sync_api")
    app, port = served
    started, real = [], app.handle
    windows = [{"n": 0, "app": "notepad.exe", "title": "notes - Notepad"},
               {"n": 1, "app": "WINWORD.EXE", "title": "Report - Word"}]  # fmt: skip

    def handle(action, body):
        if action == "windows":
            return {"windows": list(windows)}
        if action in ("teach", "act"):
            started.append((action, body))
            return {"result": "ok"}
        return real(action, body)

    monkeypatch.setattr(app, "handle", handle)
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 500, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#chat")
            page.get_by_role("textbox", name="Message").fill("add page numbers in Word")
            page.get_by_role("button", name="Do it", exact=True).click()
            card = page.get_by_role("region", name="Plan")
            card.get_by_role("listitem").first.wait_for()
            where = card.get_by_role("combobox", name="Which window")
            card.get_by_role("option", name="Report - Word").wait_for(state="attached")
            assert where.input_value() == "WINWORD.EXE|Report - Word"  # the app the goal names
            assert started == []  # the steps alone start nothing
            card.get_by_role("button", name="Do it for me").click()
            page.wait_for_timeout(500)
            assert started == [("act", {"step": 1, "windows": [1], "seconds": 600})]
            windows.pop()  # Word was closed
            card.get_by_role("button", name="Show me", exact=True).click()
            page.get_by_text("That window closed or changed").wait_for()
            assert len(started) == 1
        finally:
            edge.close()


@pytest.mark.interactive
def test_first_run_guide_uses_existing_setup_and_remembers_dismissal(served, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    from ghostcursor.providers import chatgpt, keys

    # A first run: no account yet (a connected one hides the guide).
    monkeypatch.setattr(chatgpt, "signed_in", lambda *_a, **_k: False)
    monkeypatch.setattr(keys, "get_key", lambda *_a, **_k: None)
    _, port = served
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 500, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#chat")
            guide = page.get_by_role("region", name="Getting started")
            guide.get_by_role("button", name="Check setup").click()
            assert (
                page.get_by_role("button", name="Settings").get_attribute("aria-pressed")
                == "true"
            )
            assert (
                page.get_by_role("button", name="Setup").get_attribute("aria-pressed")
                == "true"
            )
            assert page.evaluate("document.activeElement.textContent") == "Setup"
            page.reload()
            page.evaluate("setTab('chat')")
            assert page.get_by_role("region", name="Getting started").count() == 0
            assert page.evaluate("localStorage.getItem('orbyn-welcome-v1')") == "seen"

            fresh = edge.new_page(viewport={"width": 500, "height": 800})
            fresh.goto(f"http://127.0.0.1:{port}/?t=secret-token#chat")
            fresh.get_by_role("region", name="Getting started").get_by_role(
                "button", name="Start typing"
            ).click()
            assert (
                fresh.evaluate("document.activeElement.getAttribute('aria-label')")
                == "Message"
            )
            assert fresh.get_by_role("region", name="Getting started").count() == 0
        finally:
            edge.close()


@pytest.mark.interactive
def test_saved_research_card_downloads_markdown(served, tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    app, port = served
    question = "What changed?"
    answer = "Use **two** steps.\n<script>alert(1)</script>"
    with app._job_lock:
        app.background_jobs.append(
            {
                "id": "0123456789abcdef",
                "question": question,
                "answer": answer,
                "state": "finished",
                "created": 1.0,
                "ended": 2.0,
                "routine": "",
                "pinned": False,
                "archived": False,
            }
        )
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(
                accept_downloads=True, viewport={"width": 500, "height": 800}
            )
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#work")
            page.get_by_role("button", name="View result").click()
            page.get_by_role("dialog", name="Research result").wait_for()
            page.get_by_role("button", name="Close", exact=True).click()
            page.get_by_role("button", name="Keep", exact=True).click()
            page.get_by_role("button", name="Unkeep").wait_for()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="Archive", exact=True).click()
            page.get_by_role("button", name="Show archived (1)").wait_for()
            assert page.get_by_role("button", name="View result").count() == 0
            page.get_by_role("button", name="Show archived (1)").click()
            page.get_by_role("button", name="Restore").wait_for()
            page.get_by_role("button", name="Restore").click()
            page.get_by_role("button", name="Archive", exact=True).wait_for()
            page.get_by_role("button", name="Archive", exact=True).click()
            page.get_by_role("button", name="Show archived (1)").wait_for()
            assert page.get_by_role("button", name="View result").count() == 0
            page.get_by_role("button", name="Show archived (1)").click()
            page.get_by_role("button", name="Download Markdown").focus()
            page.evaluate("renderWork()")
            assert (
                page.evaluate("document.activeElement.textContent")
                == "Download Markdown"
            )
            page.get_by_role("button", name="View result").click()
            page.get_by_role("textbox", name="Question about this result").fill(
                "What are the steps?"
            )
            page.get_by_role("button", name="Ask about result").click()
            reply = page.get_by_role("status").filter(has_text="Sure.")
            reply.wait_for()
            assert reply.text_content() == "Sure."
            assert page.locator("#jobAskStop").is_hidden()  # shown only while asking
            page.get_by_role("button", name="Close", exact=True).click()
            with page.expect_download() as pending:
                page.get_by_role("button", name="Download Markdown").click()
            download = pending.value
            assert download.suggested_filename == "orbyn-research.md"
            path = tmp_path / download.suggested_filename
            download.save_as(path)
            assert path.read_text(encoding="utf-8") == f"# {question}\n\n{answer}\n"
        finally:
            edge.close()


def test_company_brain_gui_capture(tmp_path, monkeypatch):
    """GUI capture (D186): a typed note and the clipboard both land as
    candidates over HTTP -- not usable until the owner reviews them."""

    from ghostcursor.workspace.knowledge import Knowledge
    from ghostcursor.harness import act

    monkeypatch.setattr(
        act, "get_clipboard_text", lambda: "captured from the clipboard"
    )
    kb = Knowledge(tmp_path / "know.sqlite")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        assert app.state()["company_brain_available"] is True
        status, body = call(
            port, "/api/know_add", {"text": "Launch is in Q3", "source": "note"}
        )
        assert status == 200 and json.loads(body)["status"] == "candidate"
        assert call(port, "/api/know_add", {"text": "   "})[0] == 400  # empty refused
        # 14 Nov audit: the same fact again is not a second row to review, but
        # a near match may be a correction and is kept; a wall of text, a
        # non-text value and a null id are refused plainly, not with a 500.
        again = json.loads(call(port, "/api/know_add", {"text": "launch  is in q3"})[1])
        assert again["duplicate"] is True and again["fid"] == json.loads(body)["fid"]
        other = json.loads(
            call(port, "/api/know_add", {"text": "Launch is not in Q3"})[1]
        )
        assert other["duplicate"] is False and other["fid"] != again["fid"]
        kb.retire(other["fid"])
        back = json.loads(
            call(port, "/api/know_add", {"text": "Launch is not in Q3"})[1]
        )
        assert back["duplicate"] is False  # a retired fact can be added afresh
        kb.retire(back["fid"])
        assert call(port, "/api/know_add", {"text": "x" * 2001})[0] == 400
        assert call(port, "/api/know_add", {"text": 12345})[0] == 200  # stored as text
        kb.retire(json.loads(call(port, "/api/know_list")[1])["facts"][-1]["fid"])
        assert call(port, "/api/know_approve", {"fid": None})[0] == 400
        link = {"subject": "Priya", "predicate": "owns", "object": "billing"}
        first = json.loads(call(port, "/api/know_relate", link)[1])
        same = json.loads(
            call(port, "/api/know_relate", {**link, "subject": "PRIYA"})[1]
        )
        assert first["duplicate"] is False and same == {**first, "duplicate": True}
        assert call(port, "/api/know_relate", {**link, "object": "y" * 201})[0] == 400
        # Add from file: passages become candidates; a repeat adds nothing.
        passages = [
            "# Leave",
            "Staff get 25 days of leave a year.",
            "# Hours",
            "The office opens at nine on weekdays.",
        ]
        doc = {"name": "handbook.md", "material": (chr(10) * 2).join(passages)}
        got = json.loads(call(port, "/api/know_ingest", doc)[1])
        assert got == {"added": 2, "duplicate": 0}  # the two facts, not the headings
        assert json.loads(call(port, "/api/know_ingest", doc)[1]) == {
            "added": 0,
            "duplicate": got["added"],
        }
        from_file = [f for f in kb.list(scope="default") if f.source == "handbook.md"]
        assert len(from_file) == got["added"] and {f.status for f in from_file} == {
            "candidate"
        }
        for f in from_file:
            kb.retire(f.fid)
        assert (
            call(port, "/api/know_ingest", {"name": "x", "material": "y" * 100_001})[0]
            == 400
        )
        assert call(port, "/api/know_ingest", {"name": "x", "material": 5})[0] == 400
        # Tier-1 review 14 Nov: a repeat marked private makes the existing link
        # private; a file's name and text are scrubbed; a repeat from a private
        # source makes the existing fact private.
        private = json.loads(call(port, "/api/know_relate", {**link, "sensitive": True})[1])
        assert private["eid"] == first["eid"] and kb.edge(first["eid"]).sensitivity == "sensitive"
        key = "sk-proj-" + "a" * 40
        call(port, "/api/know_ingest", {"name": f"notes {key}.md", "material": f"The deploy key is {key} for now."})
        scrubbed = [f for f in kb.list(scope="default") if "deploy key" in f.text]
        assert len(scrubbed) == 1 and key not in scrubbed[0].text and key not in scrubbed[0].source
        kb.retire(scrubbed[0].fid)
        kb.mark_source_sensitive("payroll")
        launch = json.loads(call(port, "/api/know_add", {"text": "Launch is in Q3", "source": "payroll"})[1])
        assert launch["duplicate"] is True and kb.get(launch["fid"]).sensitivity == "sensitive"
        kb.classify(launch["fid"], "normal")
        kb.unmark_source_sensitive("payroll")

        status, body = call(port, "/api/know_clip", {})
        assert status == 200 and "candidate" in json.loads(body)["result"]

        facts = json.loads(call(port, "/api/know_list")[1])["facts"]
        facts = [f for f in facts if f["status"] != "retired"]
        assert len(facts) == 2 and {f["status"] for f in facts} == {"candidate"}
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_doctor_action_reports_every_capability(served):
    """Readiness over HTTP (D186): a list of named checks, each with a bool and
    a hint, so the GUI card can show what is on and how to turn on the rest."""

    _, port = served
    status, body = call(port, "/api/doctor", {})
    assert status == 200
    checks = json.loads(body)["checks"]
    assert checks and all(
        set(c) == {"name", "ready", "hint"} and isinstance(c["ready"], bool)
        for c in checks
    )
    assert any("models" in c["name"] for c in checks)


def test_know_aging_and_verify_over_http(tmp_path):
    """Aging surfacing in the GUI (D186): the panel lists usable facts nobody
    re-verified within the window, and the Verify button clears one."""
    from ghostcursor.workspace.knowledge import Knowledge, STALE_AFTER_S

    kb = Knowledge(tmp_path / "know.sqlite")
    kb.now = 1000.0
    kb.clock = lambda: kb.now
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    f = kb.add_candidate("Office VPN is 10.0.0.1.", source="net", scope="default")
    kb.approve(f.fid)
    kb.now = 1000.0 + STALE_AFTER_S + 1
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        aging = json.loads(call(port, "/api/know_aging", {})[1])["aging"]
        assert [a["fid"] for a in aging] == [f.fid]
        assert call(port, "/api/know_verify", {"fid": f.fid})[0] == 200
        assert json.loads(call(port, "/api/know_aging", {})[1])["aging"] == []
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_know_export_writes_markdown(tmp_path):
    """GUI Brain export (D186): writes a readable Markdown file and returns its
    path, mirroring the console /know export-md."""
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    app.downloads = tmp_path / "dl"
    f = kb.add_candidate("Launch is in Q3.", source="plan", scope="default")
    kb.approve(f.fid)
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        status, body = call(server.server_port, "/api/know_export", {})
        assert status == 200
        out = Path(json.loads(body)["path"])
        assert out.exists() and "Launch is in Q3." in out.read_text(encoding="utf-8")
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_know_expire_over_http(tmp_path):
    """GUI Expire button (D186): posting know_expire ends a usable fact now, so
    it drops from recall but survives as history -- the temporal counterpart to
    Retire, driven from the panel."""
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    kb.now = 1000.0
    kb.clock = lambda: kb.now
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    f = kb.add_candidate("Office VPN is 10.0.0.1.", source="net", scope="default")
    kb.approve(f.fid)
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        assert [h.fid for h in kb.recall("vpn", "default")] == [f.fid]
        assert call(port, "/api/know_expire", {"fid": f.fid})[0] == 200
        assert kb.recall("vpn", "default") == []  # expired, not recalled
        assert kb.get(f.fid) is not None  # kept as history
        listed = json.loads(call(port, "/api/know_list", {})[1])["facts"]
        assert [x["expired"] for x in listed if x["fid"] == f.fid] == [True]  # tagged
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_know_edges_review_and_expire_over_http(tmp_path):
    """GUI relationships panel (D186): know_edges lists every edge; a candidate
    can be reviewed and a reviewed one expired, from the panel."""
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    kb.now = 1000.0
    kb.clock = lambda: kb.now
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    e = kb.relate("Acme", "uses", "PG", source="doc", scope="default")  # candidate
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        edges = json.loads(call(port, "/api/know_edges", {})[1])["edges"]
        assert [x["status"] for x in edges] == ["candidate"]
        assert call(port, "/api/know_review_edge", {"eid": e.eid})[0] == 200
        assert kb.edge(e.eid).status == "reviewed"
        assert call(port, "/api/know_expire_edge", {"eid": e.eid})[0] == 200
        assert kb.related("Acme", "default") == []  # expired, not traversed
        edges = json.loads(call(port, "/api/know_edges", {})[1])["edges"]
        assert [x["expired"] for x in edges] == [True]
        assert call(port, "/api/know_review_edge", {"eid": 99})[0] >= 400  # no edge
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_know_relate_adds_a_candidate_edge_over_http(tmp_path):
    """GUI add-relationship form (D186): know_relate creates a candidate edge;
    missing a part is rejected."""
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        body = json.loads(
            call(
                port,
                "/api/know_relate",
                {"subject": "Acme", "predicate": "uses", "object": "PG"},
            )[1]
        )
        assert body["status"] == "candidate"
        e = kb.edge(body["eid"])
        assert (e.subject, e.predicate, e.object) == ("Acme", "uses", "PG")
        assert e.sensitivity == "normal"  # unticked box -> normal
        sb = json.loads(
            call(
                port,
                "/api/know_relate",
                {
                    "subject": "Root",
                    "predicate": "pw",
                    "object": "x",
                    "sensitive": True,
                },
            )[1]
        )
        assert kb.edge(sb["eid"]).sensitivity == "sensitive"  # private checkbox honored
        assert call(port, "/api/know_relate", {"subject": "A", "object": "B"})[0] >= 400
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_know_classify_marks_a_fact_and_edge_sensitive_over_http(tmp_path):
    """GUI Private/Unmark button (D186): know_classify[_edge] flips the
    sensitivity flag; sensitive rows leave the model path, unmark restores."""
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    f = kb.add_candidate("wifi password is hunter2", source="s", scope="default")
    kb.approve(f.fid)
    e = kb.relate("Acme", "uses", "PG", source="doc", scope="default")
    kb.review_edge(e.eid)
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        body = json.loads(
            call(port, "/api/know_classify", {"fid": f.fid, "sensitive": True})[1]
        )
        assert body["sensitive"] is True
        assert kb.recall("password", "default") == []  # off the model path now
        call(port, "/api/know_classify_edge", {"eid": e.eid, "sensitive": True})
        assert kb.related("Acme", "default") == []
        facts = json.loads(call(port, "/api/know_list", {})[1])["facts"]
        assert facts[0]["sensitive"] is True  # panel shows the flag
        call(port, "/api/know_classify", {"fid": f.fid, "sensitive": False})  # unmark
        assert kb.recall("password", "default")  # back on the path
        assert (
            call(port, "/api/know_classify", {"fid": 99, "sensitive": True})[0] >= 400
        )
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_know_private_source_over_http(tmp_path):
    """GUI private-source control (D186 FOLLOWUP #1): registering a source makes
    new knowledge from it sensitive at entry; listing and removal round-trip."""
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="default",
        ),
    )
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        body = json.loads(
            call(port, "/api/know_private_source", {"pattern": "1Password"})[1]
        )
        assert body["patterns"] == ["1Password"]
        # a fact ingested from a matching source is sensitive without marking
        f = kb.add_candidate("vault unlock", source="1Password app", scope="default")
        assert f.sensitivity == "sensitive"
        # listing (no pattern) just returns the set
        assert json.loads(call(port, "/api/know_private_source", {})[1])[
            "patterns"
        ] == ["1Password"]
        # removal round-trips
        gone = json.loads(
            call(
                port,
                "/api/know_private_source",
                {"pattern": "1Password", "remove": True},
            )[1]
        )
        assert gone["patterns"] == []
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_heard_goes_to_the_island_when_it_is_shown(served):
    app, _ = served
    heard = []
    app.voice_to = heard.append
    app.heard("plan my week")
    assert heard == ["plan my week"] and app.status[-1] == "Heard: plan my week"


def test_stats_answer_while_the_worker_is_busy(served, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    app, port = served
    app.busy = "Thinking"  # a long run holds the worker
    code, payload = call(port, "/api/stats", {})
    assert code == 200 and json.loads(payload)["research_answers"] == 0
    app.busy = ""


def test_a_weekdays_routine_skips_the_weekend():
    import time

    from ghostcursor.workspace.app import next_due

    friday = time.mktime(
        (2026, 10, 30, 9, 0, 0, 0, 0, -1)
    )  # Fri 30 Oct 2026, 09:00 local
    monday = time.localtime(next_due("weekdays", friday))
    assert (monday.tm_wday, monday.tm_mday, monday.tm_hour) == (0, 2, 9)
    tuesday = time.localtime(
        next_due("weekdays", time.mktime((2026, 11, 2, 9, 0, 0, 0, 0, -1)))
    )
    assert (tuesday.tm_wday, tuesday.tm_mday) == (1, 3)
    saturday = time.localtime(next_due("daily", friday))
    assert saturday.tm_wday == 5  # daily still runs at the weekend


def test_a_right_clicked_text_file_is_read_with_ask_a_files_limits(tmp_path):
    from ghostcursor.workspace.app import read_text_file

    good = tmp_path / "notes.md"
    good.write_text("The launch is on Friday.", encoding="utf-8")
    assert read_text_file(str(good)) == ("notes.md", "The launch is on Friday.")
    for name, data in [
        ("bin.dat", b"\x00\x01\x02"),
        ("latin.txt", "caf\xe9".encode("latin-1")),
        ("big.txt", b"a" * (400 * 1024 + 1)),
        ("empty.txt", b"  "),
    ]:
        (tmp_path / name).write_bytes(data)
        with pytest.raises(ValueError):
            read_text_file(str(tmp_path / name))
    with pytest.raises(ValueError):
        read_text_file(str(tmp_path / "missing.txt"))
    with pytest.raises(ValueError):
        read_text_file(str(tmp_path))  # a folder


def test_an_offered_file_is_shown_once_and_needs_the_token(served):
    app, port = served
    status, _ = call(
        port,
        "/api/offer_file",
        {"name": "notes.md", "material": "hello"},
        token="wrong",
    )
    assert status != 200 and app.offered_file is None
    status, _ = call(port, "/api/offer_file", {"name": "notes.md", "material": "hello"})
    assert status == 200
    assert (
        json.loads(call(port, "/api/state")[1])["offered_file"] == "notes.md"
    )  # the name, never the text
    assert b"hello" not in call(port, "/api/state")[1]
    assert json.loads(call(port, "/api/take_offered_file")[1]) == {
        "name": "notes.md",
        "material": "hello",
    }
    assert json.loads(call(port, "/api/take_offered_file")[1]) == {}
    assert json.loads(call(port, "/api/state")[1])["offered_file"] == ""
    for bad in (
        {"name": "x", "material": "a\0b"},
        {"name": "x", "material": " "},
        {"name": 3, "material": "a"},
        {"name": "x", "material": "a" * 100_001},
    ):
        assert call(port, "/api/offer_file", bad)[0] != 200
    assert app.offered_file is None


def test_a_second_instance_sends_the_file_as_utf8_not_escapes(monkeypatch):
    import urllib.error
    import urllib.request

    sent = {}

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return b"{}"

    def urlopen(request, timeout):
        sent["data"] = request.data
        return Reply()

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    appmod._post(
        "http://127.0.0.1:1/?t=x",
        "offer_file",
        {"name": "a", "material": "\u4e2d" * 1000},
    )
    assert len(sent["data"]) < 4000 and "\u4e2d".encode() in sent["data"]


def test_a_routine_that_meets_a_busy_worker_stays_due(tmp_path, monkeypatch):
    root = tmp_path / "briefs"
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    now = [100.0]
    app = App("trip", make_workspace=make, clock=lambda: now[0])
    try:
        app.handle("routine_create", {"question": "Find updates", "cadence": "hourly"})
        now[0] += 3600
        due = app.routines[0]["next_due"]

        def claimed(*a, **k):
            raise ValueError("another request claimed the worker")

        monkeypatch.setattr(app, "start_research_job", claimed)
        app.tick_routines()
        assert app.routines[0]["next_due"] == due  # not pushed to the next hour
    finally:
        app.close()


def test_post_refuses_a_body_the_server_would_refuse():
    from ghostcursor.workspace import app as app_mod

    with pytest.raises(ValueError, match="too large"):
        app_mod._post(
            "http://127.0.0.1:9/?t=x", "offer_file", {"material": "\x01" * 100_000}
        )


# --- background job kinds (HeyClicky "Jobs", read-only) -----------------------


@pytest.mark.parametrize("kind, method", [("deep", "deep_dive"), ("crew", "crew")])
def test_deep_research_and_crew_run_as_background_jobs(served, kind, method):
    app, port = served
    seen = {}

    class Report:
        def as_text(self):
            return f"{kind} result"

    def work(question, *, cancelled, **readonly):
        seen["question"], seen["cancelled"] = question, cancelled()
        seen["readonly"] = readonly  # background jobs must ask for read-only
        return Report()

    setattr(app.ws, method, work)
    status, _ = call(
        port, "/api/job_start", {"question": "Plan our launch", "kind": kind}
    )
    assert status == 200
    job = _wait_for_job(app, "finished")
    assert job["answer"] == f"{kind} result" and job["kind"] == kind
    assert seen["question"] == "Plan our launch" and seen["cancelled"] is False
    assert seen["readonly"] in ({"file_to_brain": False}, {"read_only": True})


@pytest.mark.parametrize("kind", ["act", "teach", "", 3, None])
def test_an_unknown_job_kind_is_refused(served, kind):
    app, port = served
    assert call(port, "/api/job_start", {"question": "x", "kind": kind})[0] == 400
    assert app.state()["jobs"] == []


def test_a_saved_job_from_before_kinds_loads_as_research(tmp_path):
    from ghostcursor.brief import brief_path

    root = tmp_path / "briefs"
    path = brief_path(root, "trip").with_suffix(".jobs.json")
    path.parent.mkdir(parents=True)
    old = {
        "id": "0000000000000000",
        "question": "q",
        "answer": "a",
        "state": "finished",
        "created": 1,
        "ended": 2,
        "routine": "",
    }
    path.write_text(
        json.dumps([old, {**old, "id": "0000000000000001", "kind": "crew"}]),
        encoding="utf-8",
    )
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    app = App("trip", make_workspace=make)
    try:
        assert sorted(j["kind"] for j in app.state()["jobs"]) == ["crew", "research"]
    finally:
        app.close()
    path.write_text(json.dumps([{**old, "kind": "act"}]), encoding="utf-8")
    app = App("trip", make_workspace=make)
    try:
        assert app.state()["jobs"] == []  # a rotten kind refuses the inbox
    finally:
        app.close()


def test_stop_lands_between_crew_steps():
    from ghostcursor.workspace.crew import run_crew

    ran = []
    ws = type(
        "W", (), {"_run_intent": lambda self, i, a, fallback, read_only=False, cancelled=None: ran.append(a) or a}
    )()
    calls = iter([False, True])
    result = run_crew(
        ws,
        "g",
        steps=(("research", "a"), ("research", "b")),
        cancelled=lambda: next(calls),
    )
    assert (
        ran == ["a"]
        and result.steps == (("research", "a"),)
        and result.results == ("a",)
    )


def test_stop_lands_between_deep_research_parts(monkeypatch):
    from ghostcursor.workspace import research

    asked = []
    monkeypatch.setattr(research, "plan_research", lambda q, g, **k: ("one", "two"))
    monkeypatch.setattr(
        research, "research", lambda sub, g, **kw: (asked.append(sub), None)[::-1]
    )
    calls = iter([False, True])
    report = research.deep_research("q", object(), cancelled=lambda: next(calls))
    assert asked == ["one"] and len(report.graphs) == 1


def test_calendar_and_mail_actions_are_read_only_views(served, monkeypatch):
    from ghostcursor.workspace import connectors

    app, port = served
    seen = []
    monkeypatch.setattr(
        connectors,
        "agenda",
        lambda days=1: seen.append(days) or [{"title": "Stand-up"}],
    )
    monkeypatch.setattr(
        connectors, "unread", lambda: [{"from": "Ana", "subject": "Hi"}]
    )
    monkeypatch.setattr(
        connectors, "connect_calendar", lambda url: seen.append(url) or 3
    )
    status, payload = call(port, "/api/calendar_agenda", {"days": "7; drop"})
    assert status == 200 and json.loads(payload)["events"][0]["title"] == "Stand-up"
    assert call(port, "/api/mail_unread", {})[0] == 200
    assert call(port, "/api/calendar_connect", {"url": ["not", "text"]})[0] == 200
    assert seen == [
        1,
        "",
    ]  # a non-integer day count and a non-string address are ignored
    for key in ("calendar_connected", "mail_connected"):
        assert isinstance(app.state()[key], bool)


def test_a_question_asked_twice_is_offered_as_a_routine_never_started():
    from ghostcursor.workspace.app import suggested_routines

    jobs = [
        {"question": "EU AI Act news", "kind": "research", "routine": ""},
        {"question": "eu ai act  NEWS", "routine": ""},  # old row, no kind
        {"question": "Plan launch", "kind": "crew", "routine": ""},
        {"question": "Plan launch", "kind": "crew", "routine": ""},
        {"question": "Weekly prices", "kind": "research", "routine": "r1"},
        {"question": "Weekly prices", "kind": "research", "routine": "r1"},
        {"question": "once", "kind": "research", "routine": ""},
    ]
    assert suggested_routines(jobs, []) == ["EU AI Act news"]
    assert suggested_routines(jobs, [{"question": "EU AI ACT news"}]) == []
    assert suggested_routines(jobs, [], dismissed={"eu ai act news"}) == []


def test_not_now_hides_a_suggestion_for_this_session(served):
    app, port = served
    with app._job_lock:
        for jid in ("0000000000000001", "0000000000000002"):
            app.background_jobs.append(
                {
                    "id": jid,
                    "question": "Same thing",
                    "answer": "a",
                    "state": "finished",
                    "created": 1,
                    "ended": 2,
                    "routine": "",
                    "pinned": False,
                    "archived": False,
                    "kind": "research",
                }
            )
    assert app.state()["suggested_routines"] == ["Same thing"]
    assert app.routines == []  # offered, never created on its own
    assert call(port, "/api/routine_dismiss", {"question": "Same thing"})[0] == 200
    assert app.state()["suggested_routines"] == []


def test_failed_routine_retries_with_backoff_not_a_whole_period(served):
    app, port = served
    now = [100.0]
    app.clock = lambda: now[0]
    calls = []

    def research(question, *, cancelled, record):
        calls.append(question)
        if len(calls) < 3:
            raise OSError("network blip")
        return "- Fact [s1]"

    app.ws.research = research
    call(port, "/api/routine_create", {"question": "Watch", "cadence": "weekly"})
    now[0] += appmod.ROUTINE_SECONDS["weekly"]
    for expected_wait in (300, 600):
        app.tick_routines()
        _wait_for_job(app, "failed")
        while app.busy:
            time.sleep(0.01)
        assert app.state()["routines"][0]["next_due"] == now[0] + expected_wait
        now[0] += expected_wait
    app.tick_routines()
    _wait_for_job(app, "finished")
    while app.busy:
        time.sleep(0.01)
    assert len(calls) == 3
    assert (
        app.state()["routines"][0]["next_due"]
        == now[0] + appmod.ROUTINE_SECONDS["weekly"]
    )


def test_a_routine_paused_mid_run_is_not_rescheduled_by_its_failure(served):
    app, port = served
    now = [100.0]
    app.clock = lambda: now[0]
    gate = threading.Event()

    def research(question, *, cancelled, record):
        gate.wait(5)
        raise OSError("network blip")

    app.ws.research = research
    rid = json.loads(
        call(port, "/api/routine_create", {"question": "Watch", "cadence": "daily"})[1]
    )["id"]
    now[0] += appmod.ROUTINE_SECONDS["daily"]
    app.tick_routines()
    assert call(port, "/api/routine_pause", {"id": rid})[0] == 200
    before = dict(app.state()["routines"][0])
    gate.set()
    _wait_for_job(app, "failed")
    while app.busy:
        time.sleep(0.01)
    after = app.state()["routines"][0]
    assert after["enabled"] is False and after["next_due"] == before["next_due"]


def test_routine_backoff_count_survives_a_restart(tmp_path):
    """FOLLOWUPS 2026-11-12: the failure count lived in memory, so a restart
    reset the backoff to 5 minutes. It is saved with the routine now."""
    root = tmp_path / "briefs"
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    now = [100.0]
    first = App("trip", make_workspace=make, clock=lambda: now[0])
    rid = first.handle("routine_create", {"question": "Watch", "cadence": "weekly"})[
        "id"
    ]
    path = first.routine_path
    first.close()
    rows = json.loads(path.read_text(encoding="utf-8"))
    rows[0]["failures"] = 2  # two failed runs before the restart
    rows[0]["next_due"] = now[0]
    path.write_text(json.dumps(rows), encoding="utf-8")

    outcome = ["fail"]

    def research(question, *, cancelled, record):
        if outcome[0] == "fail":
            raise OSError("network blip")
        return "- Fact [s1]"

    second = App("trip", make_workspace=make, clock=lambda: now[0])
    try:
        second.ws.research = research
        second.tick_routines()
        _wait_for_job(second, "failed")
        while second.busy:
            time.sleep(0.01)
        saved = json.loads(path.read_text(encoding="utf-8"))[0]
        assert saved["failures"] == 3 and saved["next_due"] == now[0] + 1200
        now[0] += 1200
        outcome[0] = "ok"
        second.tick_routines()
        _wait_for_job(second, "finished")
        while second.busy:
            time.sleep(0.01)
        assert "failures" not in json.loads(path.read_text(encoding="utf-8"))[0]
    finally:
        second.close()
    assert rid


def test_a_routine_file_with_a_bad_failure_count_is_refused(tmp_path):
    root = tmp_path / "briefs"
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=root
    )
    first = App("trip", make_workspace=make, clock=lambda: 100)
    first.handle("routine_create", {"question": "Watch", "cadence": "weekly"})
    path = first.routine_path
    first.close()
    good = json.loads(path.read_text(encoding="utf-8"))
    for bad in (0, 65, True, "2", 1.5):
        path.write_text(json.dumps([{**good[0], "failures": bad}]), encoding="utf-8")
        app = App("trip", make_workspace=make)
        try:
            assert app.routine_path is None, bad
        finally:
            app.close()
    for ok in (1, 64):
        path.write_text(json.dumps([{**good[0], "failures": ok}]), encoding="utf-8")
        app = App("trip", make_workspace=make)
        try:
            assert app.routine_path == path and app.state()["routines"], ok
        finally:
            app.close()


def test_the_companion_switch_is_saved_and_shown(tmp_path, monkeypatch):
    from ghostcursor import settings

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    make = lambda: Workspace(
        "trip", Gateway(), Brain(tmp_path / "kb.sqlite"), root=tmp_path / "briefs"
    )
    app = App("trip", make_workspace=make)
    try:
        assert app.companion_idle is True and app.state()["companion_idle"] is True  # D212
        app.handle("companion_idle", {"on": False})
        assert app.companion_idle is False and settings.companion_idle() is False
        app.handle("companion_idle", {"on": True})
        app.handle("companion_idle", {"on": "yes"})  # only a literal true turns it on
        assert app.companion_idle is False and settings.companion_idle() is False
    finally:
        app.close()
    reopened = App("trip", make_workspace=make)
    try:
        assert reopened.state()["companion_idle"] is False  # read at start
    finally:
        reopened.close()


def test_the_page_scripts_parse(tmp_path):
    """One stray brace in app.html blanks the whole workspace; parse every
    inline script with Node when it is installed."""

    import re
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    page = appmod.PAGE.read_text(encoding="utf-8")
    scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
    assert len(scripts) == 2  # the head theme script and the app
    for index, script in enumerate(scripts):
        path = tmp_path / f"script{index}.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(
            [node, "--check", str(path)], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr


def test_private_words_are_saved_listed_and_previewed_locally(served):
    _, port = served
    for bad in (None, "Acme", [1], {"a": 1}):
        assert call(port, "/api/private_terms", {"terms": bad})[0] == 400, bad
    status, body = call(port, "/api/private_terms", {"terms": ["Orion", "orion", "x"]})
    assert status == 200 and json.loads(body) == {"kept": 1}
    state = json.loads(call(port, "/api/state")[1])
    assert state["private_terms"] == ["Orion"] and state["private_terms_org"] == 0
    status, body = call(
        port, "/api/redact_preview", {"text": "Tell orion team: ada@acme.io"}
    )
    assert status == 200 and json.loads(body) == {
        "text": "Tell [NAME_1] team: [EMAIL_1]",
        "hidden": 2,
        "on": True,
    }
    for bad in (None, 5, "a" * 20_001):
        assert call(port, "/api/redact_preview", {"text": bad})[0] == 400
    assert call(port, "/api/private_terms", {"terms": []})[0] == 200
    assert json.loads(call(port, "/api/state")[1])["private_terms"] == []


def test_the_receipt_also_lists_web_searches_and_page_reads(served, tmp_path):
    from ghostcursor import audit

    app, port = served
    log = tmp_path / "requests.jsonl"
    app.ws.gateway.log_path = log
    log.write_text(
        json.dumps({"at": 5.0, "provider": "openrouter", "model": "m", "scrubbed": True, "hidden": 0}),
        encoding="utf-8",
    )
    audit.record("egress", provider="web", model=None, failure=None, images=0, clock=lambda: 9.0)
    audit.record("egress", provider="tavily", model=None, failure="search", images=0, clock=lambda: 7.0)
    audit.record("egress", provider="openrouter", model="m", failure=None, images=0, clock=lambda: 8.0)
    audit.record("plan_approved", via="teach", steps=2, clock=lambda: 10.0)
    got = json.loads(call(port, "/api/egress_log")[1])["requests"]
    assert [(r["at"], r.get("web"), r["provider"], r["failed"]) for r in got] == [
        (9.0, "page", "web", False),
        (7.0, "search", "tavily", True),
        (5.0, None, "openrouter", False),
    ]
    assert set(got[0]) == {"at", "web", "provider", "failed"}


def test_the_preview_says_when_hiding_is_off(served):
    _, port = served
    got = json.loads(call(port, "/api/redact_preview", {"text": "a@b.example"})[1])
    assert got == {"text": "[EMAIL_1]", "hidden": 1, "on": True}
    call(port, "/api/redact_egress", {"on": False})
    assert json.loads(call(port, "/api/redact_preview", {"text": "x"})[1])["on"] is False


def test_the_offline_switch_takes_only_true_or_false(served):
    from ghostcursor import policy

    _, port = served
    assert json.loads(call(port, "/api/state")[1])["local_only"] is False
    assert call(port, "/api/local_only", {"on": True})[0] == 200
    state = json.loads(call(port, "/api/state")[1])
    assert state["local_only"] is True and state["egress"] == 0
    assert not policy.allows("openrouter")
    for bad in ({}, {"on": None}, {"on": 0}, {"on": "false"}):
        assert call(port, "/api/local_only", bad)[0] == 400
    assert json.loads(call(port, "/api/state")[1])["local_only"] is True  # still on
    assert call(port, "/api/read_link", {"url": "https://example.com/"})[0] == 400
    assert call(port, "/api/local_only", {"on": False})[0] == 200
    assert json.loads(call(port, "/api/state")[1])["egress"] == 2


def test_agent_access_is_opt_in_and_shows_in_the_receipt(served, tmp_path):
    from ghostcursor import audit

    app, port = served
    app.ws.gateway.log_path = tmp_path / "requests.jsonl"  # never this PC's log
    assert json.loads(call(port, "/api/state")[1])["agent_access"] is False
    call(port, "/api/agent_access", {"on": "yes"})
    assert json.loads(call(port, "/api/state")[1])["agent_access"] is False  # only true
    call(port, "/api/agent_access", {"on": True})
    state = json.loads(call(port, "/api/state")[1])
    assert state["agent_access"] is True and "ghostcursor.agent_server" in state["agent_command"]
    audit.record("egress", provider="agents", model=None, failure="refused", images=0, clock=lambda: 3.0)
    got = json.loads(call(port, "/api/egress_log")[1])["requests"]
    assert got == [{"at": 3.0, "web": "agent", "provider": "agents", "failed": True}]


def _export_app(tmp_path):
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    app = App(
        "trip",
        make_workspace=lambda: Workspace(
            "trip",
            Gateway(),
            Brain(tmp_path / "kb.sqlite"),
            root=tmp_path / "briefs",
            knowledge=kb,
            kb_scope="Acme Team",
        ),
    )
    app.downloads, app.skills_dir = tmp_path / "dl", tmp_path / "skills"
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return kb, app, server


def test_skills_file_and_test_cases_hold_only_reviewed_scrubbed_content(tmp_path):
    from ghostcursor import settings
    from ghostcursor.providers import parse_teach_plan
    from ghostcursor.workspace import task_skills

    kb, app, server = _export_app(tmp_path)
    port = server.server_port
    try:
        assert call(port, "/api/skills_export", {})[0] == 400  # nothing yet
        assert call(port, "/api/evals_export", {})[0] == 400
        ok = kb.add_candidate("Refunds over 500 need Priya Nair, ada@acme.io", source="handbook", scope="Acme Team")
        kb.approve(ok.fid)
        kb.add_candidate("unreviewed gossip", source="chat", scope="Acme Team")
        private = kb.add_candidate("Zeus refunds are waived", source="memo", scope="Acme Team")
        kb.approve(private.fid)
        kb.classify(private.fid, "sensitive")
        settings.set_private_terms(["Priya Nair"])
        plan = parse_teach_plan(json.dumps({"steps": [
            {"instruction": "Open Billing for Priya Nair", "expected_change": "chosen_disappears"},
            {"instruction": "Click Refund", "expected_change": "chosen_disappears"}]}))
        task_skills.save_skill("Issue refund", plan, dest_dir=app.skills_dir)
        (app.skills_dir / "broken.json").write_text("{not a plan", encoding="utf-8")
        task_skills.save_skill("Call Priya Nair", plan, dest_dir=app.skills_dir)

        status, body = call(port, "/api/skills_export", {})
        got = json.loads(body)
        assert status == 200 and (got["facts"], got["workflows"]) == (1, 2)
        assert "## call [NAME_1]" in Path(got["path"]).read_text(encoding="utf-8")
        text = Path(got["path"]).read_text(encoding="utf-8")
        assert text.startswith("---\nname: orbyn-acme-team\ndescription: ")
        assert "- Refunds over 500 need [NAME_1], [EMAIL_1] (source: handbook)" in text
        assert "## issue refund\n\n1. Open Billing for [NAME_1]\n2. Click Refund" in text
        for leak in ("Priya", "ada@acme.io", "gossip", "Zeus", "broken"):
            assert leak not in text, leak

        status, body = call(port, "/api/evals_export", {})
        got = json.loads(body)
        assert status == 200 and got["cases"] == 2
        rows = [json.loads(x) for x in Path(got["path"]).read_text(encoding="utf-8").splitlines()]
        assert rows[0]["id"] == "call [NAME_1]" and "Priya" not in json.dumps(rows)
        rows = rows[1:]
        assert rows == [{"id": "issue refund", "input": "How do I issue refund?",
                         "expected_steps": ["Open Billing for [NAME_1]", "Click Refund"]}]
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_audit_summary_and_export(served, tmp_path):
    import time as _time

    from ghostcursor import audit

    app, port = served
    app.downloads = tmp_path / "dl"
    got = json.loads(call(port, "/api/audit_summary")[1])
    assert got == {"intact": True, "lines": 0, "broken_at": None, "days": 30, "oldest": None, "events": {}, "sent": {}}
    now = _time.time()
    audit.record("egress", provider="openrouter", model="m", failure=None, images=0, clock=lambda: now)
    audit.record("egress", provider="web", model=None, failure=None, images=0, clock=lambda: now)
    audit.record("plan_approved", via="teach", steps=2, clock=lambda: now)
    audit.record("plan_approved", via="teach", steps=2, clock=lambda: now - 40 * 86400)  # too old
    got = json.loads(call(port, "/api/audit_summary")[1])
    assert got["intact"] is True and got["lines"] == 4
    assert got["events"] == {"egress": 2, "plan_approved": 1}
    assert got["sent"] == {"openrouter": 1, "web": 1}
    assert got["oldest"] == round(now - 40 * 86400, 3)
    out = json.loads(call(port, "/api/audit_export", {})[1])
    assert out["intact"] is True and out["lines"] == 4 and Path(out["path"]).exists()
    path = audit.default_path()
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join([lines[0], lines[2], lines[3]]) + "\n", encoding="utf-8")  # one removed
    got = json.loads(call(port, "/api/audit_summary")[1])
    assert got["intact"] is False and got["broken_at"] == 2


def test_the_page_says_whether_a_local_model_is_up_only_when_offline(served, monkeypatch):
    from ghostcursor.workspace import app as app_mod

    _, port = served
    asked = []
    monkeypatch.setattr(app_mod, "_local_model_up", lambda: asked.append(1) or False)
    assert json.loads(call(port, "/api/state")[1])["local_ready"] is None and not asked
    call(port, "/api/local_only", {"on": True})
    assert json.loads(call(port, "/api/state")[1])["local_ready"] is False and asked


def test_the_page_tells_the_organisations_level_from_the_persons_switch(served, monkeypatch):
    from ghostcursor import policy

    _, port = served
    monkeypatch.setattr(policy, "_value", lambda name: {"MaxEgress": 1}.get(name))
    call(port, "/api/local_only", {"on": True})
    state = json.loads(call(port, "/api/state")[1])
    assert (state["egress"], state["org_egress"], state["managed"]) == (0, 1, True)


def test_keep_secrets_hidden_is_opt_in(served):
    _, port = served
    assert json.loads(call(port, "/api/state")[1])["keep_secrets_hidden"] is False
    call(port, "/api/keep_secrets_hidden", {"on": "yes"})
    assert json.loads(call(port, "/api/state")[1])["keep_secrets_hidden"] is False
    call(port, "/api/keep_secrets_hidden", {"on": True})
    assert json.loads(call(port, "/api/state")[1])["keep_secrets_hidden"] is True


def test_handing_a_file_to_the_running_app_never_uses_a_proxy(monkeypatch):
    import urllib.error
    import urllib.request

    from ghostcursor.workspace import app as app_mod

    seen = []

    class Opened:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return b"{}"

    real = urllib.request.build_opener

    def spy(*hs):
        seen.append([getattr(h, "proxies", "?") for h in hs])
        opener = real(*hs)
        opener.open = lambda request, timeout=None: Opened()
        return opener

    monkeypatch.setattr(urllib.request, "build_opener", spy)
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: seen.append("plain") or Opened())
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.corp:8080")
    app_mod._post("http://127.0.0.1:9/?t=tok", "offer_file", {"name": "a", "text": "b"})
    assert seen == [[{}]]  # a proxy is set: the no-proxy opener, never urlopen


def test_a_picked_message_becomes_candidate_facts_for_review(tmp_path, monkeypatch):
    from ghostcursor.workspace import connectors
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    app = App("trip", make_workspace=lambda: Workspace("trip", Gateway(), Brain(tmp_path / "kb.sqlite"),
              root=tmp_path / "briefs", knowledge=kb, kb_scope="default"))
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(connectors, "mail_connected", lambda: True)
    monkeypatch.setattr(connectors, "message_text", lambda mid, subject: (subject, "Refunds over 500 need a manager.\n\nPricing exceptions go to Sam."))
    try:
        status, body = call(server.server_port, "/api/mail_to_brain", {"id": "2", "subject": "Policy"})
        assert status == 200 and json.loads(body) == {"added": 2, "duplicates": 0}
        facts = kb.list(scope="default")
        assert {f.status for f in facts} == {"candidate"} and facts[0].source == "mail: Policy"
        assert kb.recall("refunds", "default") == []  # nothing usable until reviewed
        status, body = call(server.server_port, "/api/mail_to_brain", {"id": "2", "subject": "Policy"})
        assert json.loads(body) == {"added": 0, "duplicates": 2}
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_exports_never_overwrite_an_earlier_one(tmp_path):
    from ghostcursor.workspace.app import _fresh

    a = _fresh(tmp_path, "team.company-brain", ".md"); a.write_text("first", encoding="utf-8")
    b = _fresh(tmp_path, "team.company-brain", ".md")
    assert a != b and a.read_text(encoding="utf-8") == "first"
    assert a.name.startswith("team.company-brain-") and a.suffix == ".md"


def test_the_receipt_reads_only_the_end_of_a_long_log(tmp_path):
    from ghostcursor.workspace.app import _tail_lines

    log = tmp_path / "l.jsonl"
    log.write_text("".join(f"line {i}\n" for i in range(100_000)), encoding="utf-8")
    assert _tail_lines(log, 3) == ["line 99997", "line 99998", "line 99999"]
    assert _tail_lines(log, 3, chunk=20) == ["line 99999"]  # 20 bytes: the cut first line is dropped
    short = tmp_path / "s.jsonl"; short.write_text("a\nb\n", encoding="utf-8")
    assert _tail_lines(short, 10) == ["a", "b"]


def test_an_unexpected_request_error_leaves_a_local_record(served, monkeypatch):
    from ghostcursor.workspace import crashlog

    app, port = served
    kept = []
    monkeypatch.setattr(crashlog, "write_crash", lambda exc: kept.append(type(exc).__name__))

    def boom(*a, **k):
        raise RuntimeError("store busy")

    monkeypatch.setattr(app, "handle", boom)
    status, body = call(port, "/api/know_aging", {})
    assert status == 500 and "store busy" in body.decode() and kept == ["RuntimeError"]
    assert body.decode().startswith('{"error": "Orbyn hit a problem it did not expect')  # plain words first


def test_a_suggested_goal_is_shown_and_only_ever_put_in_the_message_box(served, tmp_path, monkeypatch):
    from ghostcursor.workspace import agent_inbox

    path = tmp_path / "goals.sealed"
    monkeypatch.setattr(agent_inbox, "_path", lambda: path)
    sid = agent_inbox.suggest("Build the Q3 deck", "review on Friday", "agent")
    app, port = served
    state = json.loads(call(port, "/api/state")[1])
    assert state["agent_goals"] == [{"id": sid, "goal": "Build the Q3 deck", "why": "review on Friday"}]
    turns_before = len(state["turns"])
    status, body = call(port, "/api/agent_goal_use", {"id": sid})
    assert status == 200 and json.loads(body) == {"goal": "Build the Q3 deck"}
    state = json.loads(call(port, "/api/state")[1])
    assert state["agent_goals"] == [] and len(state["turns"]) == turns_before  # nothing sent or started
    assert call(port, "/api/agent_goal_use", {"id": sid})[0] == 400  # taken once
    for bad in (None, 5, "../x", "a" * 33):
        assert call(port, "/api/agent_goal_dismiss", {"id": bad})[0] == 400


def test_export_names_stay_inside_downloads_and_request_error_logs_are_rate_limited(tmp_path):
    from ghostcursor.workspace.app import _fresh, _note_request_error

    out = _fresh(tmp_path / "dl", "../../evil" + chr(92) + "x", ".md")
    assert out.parent == tmp_path / "dl" and ".." not in out.name and out.exists()
    from ghostcursor.workspace import app as app_mod

    app_mod._last_error_log[0] = 0.0  # other tests may have logged already
    assert _note_request_error(now=1000.0) is True
    assert _note_request_error(now=1030.0) is False  # within a minute
    assert _note_request_error(now=1061.0) is True


def test_extracted_facts_land_as_candidates_and_need_a_local_model(tmp_path, monkeypatch):
    from ghostcursor.providers.errors import FailureKind, ProviderError
    from ghostcursor.workspace.knowledge import Knowledge

    kb = Knowledge(tmp_path / "know.sqlite")
    gateway = Gateway()
    app = App("trip", make_workspace=lambda: Workspace("trip", gateway, Brain(tmp_path / "kb.sqlite"),
              root=tmp_path / "briefs", knowledge=kb, kb_scope="default"))
    server = make_server(app, "secret-token")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_port
    try:
        seen = {}

        def extract(name, material, *, cancelled):
            seen["cancelled"] = cancelled  # the page's Stop reaches the model call
            return ("Refunds over 500 need a manager.",)

        monkeypatch.setattr(gateway, "extract_facts", extract, raising=False)
        status, body = call(port, "/api/know_extract", {"name": "policy.md", "material": "some policy text"})
        assert status == 200 and json.loads(body) == {"added": 1, "duplicate": 0, "found": 1}
        (f,) = kb.list(scope="default")
        assert f.status == "candidate" and f.source == "extracted: policy.md"
        assert kb.recall("refunds", "default") == []  # nothing usable before review
        assert seen["cancelled"] == app.stop.is_set
        # Refused before any model is asked (the stand-in above would accept them).
        for bad in (None, "", "x" * 20_001, "a" + chr(0) + "b"):
            assert call(port, "/api/know_extract", {"name": "p.md", "material": bad})[0] == 400

        def no_model(name, material, *, cancelled):
            raise ProviderError(FailureKind.NOT_CONFIGURED, "ollama")

        monkeypatch.setattr(gateway, "extract_facts", no_model)
        status, body = call(port, "/api/know_extract", {"name": "p.md", "material": "text"})
        assert status == 400 and "start Ollama" in body.decode()
    finally:
        server.shutdown()
        app.close()
        kb.close()


def test_act_from_the_page_keeps_the_agents_deny_list_and_never_runs_with_none(
    served, monkeypatch
):
    # As the console: an emptied box must not drop the agent's list or the
    # default one (rule 2: Act asks before or refuses risky controls).
    app, port = served
    seen = []
    monkeypatch.setattr(app, "hwnds", lambda numbers: [1])
    monkeypatch.setattr(app.ws, "teach_plan", lambda step: "plan")
    monkeypatch.setattr(type(app.ws), "goal", property(lambda self: "file the report"))
    monkeypatch.setattr(app, "_teach", lambda *a: seen.append(a[-1]) or 0)
    call(port, "/api/act", {"step": 1, "windows": [0], "deny": []})
    app.ws.active_deny = ("archive",)
    call(port, "/api/act", {"step": 1, "windows": [0], "deny": ["print"]})
    assert "delete" in seen[0] and "send" in seen[0]
    assert seen[1] == ["archive", "print"]


def test_ollama_is_never_looked_up_in_the_current_folder(monkeypatch, tmp_path):
    # "Ask Orbyn about this file" can start Orbyn in a folder someone else
    # controls; a planted ollama.exe there must not be found.
    import os

    (tmp_path / "ollama.exe").write_bytes(b"")
    monkeypatch.chdir(tmp_path)
    # The case that matters: a normal shell, where Windows searches the
    # current folder unless this variable is set.
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.setenv("PATH", r"C:\Windows" + os.pathsep + ".")

    def down(*a, **k):
        raise OSError

    monkeypatch.setattr(appmod.socket, "create_connection", down)
    started = []
    monkeypatch.setattr(appmod.subprocess, "Popen", lambda *a, **k: started.append(a[0]))
    appmod._ensure_ollama()
    assert started == []


def test_ollama_is_found_in_a_quoted_folder_but_not_a_drive_less_one(monkeypatch, tmp_path):
    import os

    (tmp_path / "ollama.exe").write_bytes(b"")
    monkeypatch.setenv("PATH", '"' + str(tmp_path) + '"')
    assert appmod._find_ollama() == os.path.join(str(tmp_path), "ollama.exe")
    drive_less = os.path.splitdrive(str(tmp_path))[1]  # "\Users\..." on the current drive
    monkeypatch.setenv("PATH", drive_less)
    assert appmod._find_ollama() is None


TYPING_CHECK = r"""const fs = require("fs");
const page = fs.readFileSync(process.argv[2], "utf8");
const src = page.match(/function typingIn\(id\) \{[\s\S]*?\n\}/)[0];

function field(tag, value) {
  return { tagName: tag, value };
}
function makeRoot(fields) {
  return {
    contains: (n) => fields.includes(n),
    querySelectorAll: () => fields.filter((f) => f.tagName === "INPUT" || f.tagName === "TEXTAREA"),
  };
}
const empty = field("INPUT", "");
const filled = field("INPUT", "Refunds need a manager");
const roots = { a: makeRoot([empty]), b: makeRoot([filled]) };
const document = { activeElement: null };
const $ = (id) => roots[id];
const typingIn = new Function("$", "document", src + "; return typingIn;")($, document);

const results = [];
results.push(["idle tab re-renders", typingIn("a") === false]);
results.push(["text in a box holds the render", typingIn("b") === true]);
document.activeElement = empty;
results.push(["a focused empty box holds the render", typingIn("a") === true]);
for (const [name, ok] of results) console.log((ok ? "ok   " : "FAIL ") + name);
process.exit(results.every(([, ok]) => ok) ? 0 : 1);
"""


def test_a_poll_never_rebuilds_a_tab_over_what_the_person_is_typing(tmp_path):
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node is not installed")
    script = tmp_path / "typing_check.js"
    script.write_text(TYPING_CHECK, encoding="utf-8")
    result = subprocess.run(
        [node, str(script), str(appmod.PAGE)], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr



def test_the_plan_tab_shows_what_each_step_types_or_presses(tmp_path):
    # Audit 26 Nov: the page listed only each step's wording.
    from ghostcursor.providers import ExpectedChange, PlanStep, TeachPlan

    app = App("show", make_workspace=lambda: Workspace("show", Gateway(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "r"))
    try:
        app.ws._propose(TeachPlan((
            PlanStep("Tidy the draft", ExpectedChange.CHOSEN_STATE_CHANGES, "keys", "alt+s"),
        )))
        assert app.state()["plan"]["steps"] == ["Tidy the draft [presses alt+s]"]
    finally:
        app.close()


def test_the_approval_line_is_never_cut(tmp_path):
    app = App("cut", make_workspace=lambda: Workspace("cut", Gateway(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "r"))
    try:
        steps = "; ".join(f"{n}. Step {n} [types \"{'x' * 60}\"]" for n in range(1, 21))
        # As a run really says it: with the phase in front (review 10 Dec).
        app.say("[confirm_risk] Step 1/1: Type [types \"" + "z" * 900 + "\"]")
        assert app.status[-1].endswith("z\"]")
        app.say("[approve] Approve to let Orbyn do: " + steps)
        app.say("y" * 1000)
        assert app.status[-2].endswith("20. Step 20 [types \"" + "x" * 60 + "\"]")
        assert len(app.status[-1]) == 300
    finally:
        app.close()



def test_without_edge_the_page_opens_with_a_one_time_code(served, monkeypatch):
    # Audit 26 Nov: the default browser kept the page token in its history.
    import urllib.error
    import urllib.request

    app, port = served
    opened = []
    monkeypatch.setattr(appmod, "EDGE", Path("Z:/no/msedge.exe"))
    monkeypatch.setattr("webbrowser.open", opened.append)
    appmod.open_window(f"http://127.0.0.1:{port}/?t=secret-token")
    assert len(opened) == 1 and "secret-token" not in opened[0] and "?c=" in opened[0]
    first = urllib.request.urlopen(opened[0], timeout=5)
    assert first.status == 200 and b"secret-token" in first.read()
    with pytest.raises(urllib.error.HTTPError) as used:
        urllib.request.urlopen(opened[0], timeout=5)  # used once: dead in the history
    assert used.value.code == 410 and b"already used" in used.value.read()
    assert b"secret-token" not in USED_LINK
    code = app.launch_code()
    app.clock = lambda: time.time() + 3600
    assert not app.use_launch_code(code)  # and it expires



def test_expired_launch_codes_are_dropped(tmp_path):
    app = App("codes", make_workspace=lambda: Workspace("codes", Gateway(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "r"))
    try:
        now = [1000.0]
        app.clock = lambda: now[0]
        old = app.launch_code()
        now[0] += app.LAUNCH_CODE_S + 1
        app.launch_code()
        assert old not in app._codes and len(app._codes) == 1
    finally:
        app.close()



def test_start_with_windows_is_a_startup_shortcut_on_and_off(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    exe = tmp_path / "Orbyn" / "Orbyn.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    assert not appmod.autostart_on()
    page = threading.Thread(target=appmod.set_autostart, args=(True,), kwargs={"exe": exe})
    page.start()  # as the page asks for it: on a thread of its own
    page.join(20)
    assert appmod.autostart_on() and appmod._startup_link().name == "Orbyn.lnk"
    appmod.set_autostart(False)
    assert not appmod.autostart_on()
    with pytest.raises(ValueError, match="installed"):
        appmod.set_autostart(True)  # from source there is nothing to start


def test_new_chat_starts_a_fresh_goal_and_a_slash_command_is_never_the_goal(tmp_path):
    ws = Workspace("fresh", Gateway(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "r")
    from ghostcursor.brief import append_turn

    append_turn(ws.root, ws.topic, "user", "/doctor")
    append_turn(ws.root, ws.topic, "user", "Plan the Q3 offsite")
    assert ws.goal == "Plan the Q3 offsite"
    ws.new_chat()
    assert ws.goal == "" and ws.turns == ()
    append_turn(ws.root, ws.topic, "user", "Book a room")
    assert ws.goal == "Book a room" and len(ws.all_turns) == 4  # the old chat stays saved


def test_today_gathers_events_mail_and_finished_research_and_says_what_is_missing(tmp_path, monkeypatch):
    from ghostcursor.workspace import connectors

    app = App("today", make_workspace=lambda: Workspace("today", Gateway(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "r"))
    try:
        monkeypatch.setattr(connectors, "calendar_connected", lambda: True)
        monkeypatch.setattr(connectors, "agenda", lambda days=1: [{"start": "2026-11-27T09:00", "all_day": False, "title": "Stand-up", "location": ""}])
        monkeypatch.setattr(connectors, "mail_connected", lambda: False)
        now = app.clock()
        app.background_jobs[:] = [
            {"id": "a", "question": "Q3 market", "state": "finished", "ended": now - 3600},
            {"id": "b", "question": "old one", "state": "finished", "ended": now - 3 * 86400},
        ]
        d = app.handle("today", {})
        assert [e["title"] for e in d["events"]] == ["Stand-up"] and d["mail"] == []
        assert [j["question"] for j in d["finished"]] == ["Q3 market"]
        assert any("Mail not connected" in n for n in d["notes"])
        monkeypatch.setattr(connectors, "agenda", lambda days=1: (_ for _ in ()).throw(ValueError("calendar down")))
        assert any("calendar down" in n for n in app.handle("today", {})["notes"])  # a part fails, the card stays
    finally:
        app.close()


def test_replies_are_read_aloud_only_when_switched_on(tmp_path, monkeypatch):
    from ghostcursor import settings

    monkeypatch.setattr(settings, "_default_path", lambda: tmp_path / "settings.json", raising=False)
    app = App("aloud", make_workspace=lambda: Workspace("aloud", Gateway(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "r"))
    said = []
    app._speaker = type("S", (), {"say": lambda self, t: said.append(t), "stop": lambda self: None})()
    try:
        monkeypatch.setattr(settings, "read_aloud", lambda path=None: False)
        app.speak("hello")
        assert said == []
        monkeypatch.setattr(settings, "read_aloud", lambda path=None: True)
        app.speak("hello")
        app.speak("   ")
        assert said == ["hello"]
    finally:
        app.close()


def test_a_voice_request_never_hides_a_question(tmp_path):
    app = App("ask", make_workspace=lambda: Workspace("ask", Gateway(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "r"))
    try:
        app.busy = "Acting"
        app.say("[approve] Approve to let Orbyn do: 1. Click Save")
        app.heard("what time is it")
        assert app.status[-1].startswith("[approve]")
        app.busy = ""
    finally:
        app.close()


@pytest.mark.interactive
@pytest.mark.parametrize("how", ["Escape", "Stop", "Close"])
def test_stopping_a_check_of_many_files_sends_no_more(served, tmp_path, monkeypatch, how):
    """Review 11 Dec: ESC stopped one file and the rest still went out."""

    playwright = pytest.importorskip("playwright.sync_api")
    app, port = served
    sent, stopped, real = [], threading.Event(), app.handle

    def handle(action, body):
        if action == "check_document":
            sent.append(body["name"])
            app.busy = "Checking a document"
            stopped.wait(10)
            app.busy = ""
            raise ValueError("Stopped.")
        if action == "stop":
            stopped.set()
        return real(action, body)

    monkeypatch.setattr(app, "handle", handle)
    files = []
    for n in range(3):
        files.append(str(tmp_path / f"f{n}.txt"))
        (tmp_path / f"f{n}.txt").write_text("some words", encoding="utf-8")
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 640, "height": 860})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token")
            page.get_by_role("button", name="Tools").click()  # every tool is in the Tools menu
            page.get_by_role("button", name="Check a document").first.click()
            page.locator("#sheet input[type=file]").set_input_files(files)
            page.locator("#sheet textarea").fill("It is signed")
            page.get_by_role("button", name="Check", exact=True).click()
            deadline = time.monotonic() + 8
            while not sent and time.monotonic() < deadline:
                page.wait_for_timeout(100)
            page.wait_for_timeout(500)  # the page has seen that Orbyn is busy
            if how == "Escape":
                page.keyboard.press("Escape")
            else:
                page.locator("#sheet").get_by_role("button", name=how, exact=True).click()
                if how == "Close":
                    stopped.set()  # that file ends; the others must not start
            page.wait_for_timeout(2000)
            assert sent == ["f0.txt"]
        finally:
            stopped.set()
            edge.close()


@pytest.mark.interactive
@pytest.mark.parametrize("screen", ["Check a document", "Compare documents", "Ask a file"])
@pytest.mark.parametrize("how", ["Escape", "Close"])
def test_nothing_is_sent_when_stopped_while_a_file_is_read(served, tmp_path, monkeypatch, screen, how):
    """Review 11 Dec: Stop during a PDF's reading was lost, and it was sent."""

    playwright = pytest.importorskip("playwright.sync_api")
    app, port = served
    reading, go_on, sent, real = threading.Event(), threading.Event(), [], app.handle

    def handle(action, body):
        if action == "file_text":
            reading.set()
            go_on.wait(10)
            return {"material": "some words", "signs": []}
        if action in ("check_document", "tool_run", "ask_file"):
            sent.append(action)
            raise ValueError("no")
        return real(action, body)

    monkeypatch.setattr(app, "handle", handle)
    files = []
    for n in range(2):
        files.append(str(tmp_path / f"f{n}.pdf"))
        (tmp_path / f"f{n}.pdf").write_bytes(b"%PDF-")
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 640, "height": 860})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token")
            page.get_by_role("button", name="Tools").click()  # every tool is in the Tools menu
            page.get_by_role("button", name=screen).first.click()
            page.locator("#sheet input[type=file]").wait_for()
            page.locator("#sheet input[type=file]").set_input_files(files if screen != "Ask a file" else files[0])
            if screen != "Compare documents":
                page.locator("#sheet textarea").fill("It is signed")
            start = {"Check a document": "Check", "Compare documents": "Work it out", "Ask a file": "Ask file"}[screen]
            page.locator("#sheet").get_by_role("button", name=start, exact=True).click()
            deadline = time.monotonic() + 8
            while not reading.is_set() and time.monotonic() < deadline:
                page.wait_for_timeout(50)
            assert reading.is_set()
            if how == "Escape":
                page.keyboard.press("Escape")
            else:
                page.locator("#sheet").get_by_role("button", name="Close", exact=True).click()
            page.wait_for_timeout(300)
            go_on.set()
            page.wait_for_timeout(1500)
            assert sent == []
        finally:
            go_on.set()
            edge.close()



def test_a_second_opinion_on_the_plan_advises_and_never_runs_it(served):
    app, port = served
    status, body = call(port, "/api/critique", {})
    assert status == 200 and "no plan" in json.loads(body)["result"]
    from ghostcursor.providers import Critique, ExpectedChange, PlanStep, TeachPlan

    import types

    app.ws.proposal = types.SimpleNamespace(
        plan=TeachPlan((PlanStep("Delete the old file", ExpectedChange.CHOSEN_DISAPPEARS),))
    )
    app.ws.gateway.complete = lambda *a, **k: Critique("caution", ("step 1 deletes a file",))
    status, body = call(port, "/api/critique", {})
    result = json.loads(body)["result"]
    assert status == 200 and "caution" in result and "deletes" in result
    assert not app.runs() or all(r.get("mode") != "act" for r in app.runs())


def test_past_chats_are_searched_on_this_computer(served, tmp_path):
    from ghostcursor.brief import append_turn, search_briefs

    app, port = served
    root = app.ws.root
    append_turn(root, "trip", "user", "Find a cheap flight to Lisbon in May", at="2026-12-01T10:00:00Z")
    append_turn(root, "taxes", "assistant", "Your LISBON receipts go under travel", at="2026-12-02T10:00:00Z")
    append_turn(root, "taxes", "user", "nothing here", at="2026-12-03T10:00:00Z")
    (root / "broken.md").write_bytes(b"\xff\xfe not utf-8")
    hits = search_briefs(root, "lisbon")
    assert [h["topic"] for h in hits] == ["taxes", "trip"]  # newest first, any case
    assert search_briefs(root, "lisbon flight")[0]["topic"] == "trip"  # every word
    assert search_briefs(root, "   ") == []
    status, body = call(port, "/api/chat_search", {"text": "Lisbon"})
    assert status == 200 and len(json.loads(body)["hits"]) == 2


def test_chat_offers_a_job_and_a_plain_yes_starts_it(served):
    """Orbyn asks in words ("Want me to research this?"); a plain yes typed in
    chat starts that job for the message it was offered on. Anything else is
    an ordinary message and the offer goes away. No slash commands."""

    app, _port = served
    asked, said = [], []

    def discuss(message, **_kw):
        said.append(message)
        app.ws.suggestion = "research" if "subsidies" in message else ""
        return "reply"

    app.ws.discuss = discuss
    app.ws.research = lambda q, **_kw: asked.append(q) or "cited answer"
    app.handle("say", {"text": "solar subsidies in India"})
    assert app.state()["suggest"] == "research"
    assert app.handle("say", {"text": "Yes please!"}) == {"answer": "cited answer", "did": "research"}
    assert asked == ["solar subsidies in India"] and said == ["solar subsidies in India"]
    assert app.state()["suggest"] == ""
    # The offer is used once: another yes is just a message.
    app.handle("say", {"text": "yes"})
    assert asked == ["solar subsidies in India"] and said[-1] == "yes"
    # Anything that is not a plain yes is a normal message; the offer is gone.
    app.handle("say", {"text": "solar subsidies in India"})
    app.handle("say", {"text": "yes, but only for Kerala"})
    app.handle("say", {"text": "sure"})
    assert asked == ["solar subsidies in India"]
    assert said[-2:] == ["yes, but only for Kerala", "sure"]


def test_show_me_and_do_it_make_the_steps_for_what_was_typed(served, monkeypatch):
    """One press: the words are the goal and the steps come at once. Nothing
    starts by itself, and a model that is away is said in the chat."""

    app, _ = served
    app.handle("say", {"text": "hello there"})
    assert app.handle("plan", {"text": "add page numbers in Word"}) == {"planned": True}
    assert app.ws.goal == "add page numbers in Word" and app.ws.plan is not None and not app.busy
    assert [t.text for t in app.ws.turns if t.speaker == "user"][-1] == "add page numbers in Word"
    monkeypatch.setattr(app.ws, "make_plan", lambda *_a, **_k: None)
    assert app.handle("plan", {"text": "turn on dark mode"}) == {"planned": False}
    assert app.ws.turns[-1].text.startswith("(no reply:")


def test_looking_for_windows_keeps_the_offer_in_the_chat(served, monkeypatch):
    from ghostcursor.harness import binding

    monkeypatch.setattr(binding, "bindable_windows", lambda: [])
    app, _ = served
    app.ws.suggestion, app.offer_about = "research", "fees"
    assert app.handle("windows", {}) == {"windows": [], "open": ""}
    assert (app.ws.suggestion, app.offer_about) == ("research", "fees")


def test_one_press_listens_and_a_missing_speech_model_is_said(served, monkeypatch):
    from ghostcursor import listen, voice

    app, _ = served
    monkeypatch.setattr(appmod, "_voice_ready", lambda: True)
    monkeypatch.setattr("ghostcursor.harness.teach_live._escape_pressed", lambda: False)
    monkeypatch.setattr(listen, "record_utterance", lambda stop: [0.1])
    monkeypatch.setattr(voice, "transcribe", lambda _s: "add page numbers")
    assert app.handle("voice", {}) == {"draft": "add page numbers", "command": False}  # no second press

    def missing(_samples):
        raise OSError("no such model")

    monkeypatch.setattr(voice, "transcribe", missing)
    with pytest.raises(ValueError, match="speech model"):
        app.handle("voice", {})


def test_a_plain_yes_is_a_short_fixed_phrase():
    from ghostcursor.workspace.app import _plain_yes

    for yes in ("yes", "Yes!", "yeah", "sure.", "ok", "okay", "go ahead", "do it", "yes please", "please do", "haan"):
        assert _plain_yes(yes), yes
    for other in ("no", "not now", "yes but cheaper", "sure, tell me more first", "", "yesterday", "okay so what about Kerala"):
        assert not _plain_yes(other), other


@pytest.mark.interactive
def test_a_connected_account_shows_no_setup_card(served, monkeypatch):
    playwright = pytest.importorskip("playwright.sync_api")
    from ghostcursor.providers import chatgpt

    monkeypatch.setattr(chatgpt, "signed_in", lambda *_a, **_k: True)
    _, port = served
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 500, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#chat")
            page.get_by_role("button", name="Show me how").wait_for()
            for _ in range(100):  # wait_for_function needs eval, which the page forbids
                if page.evaluate("modelReady === true"):
                    break
                page.wait_for_timeout(100)
            assert page.evaluate("modelReady === true")
            assert page.get_by_role("region", name="Getting started").count() == 0
        finally:
            edge.close()


def test_a_note_the_person_adds_is_kept_and_a_secret_is_refused(served):
    """Memory has an "Add" box: the person's own words become a kept fact
    (the same promotion rule as chat); a key or password is refused."""

    app, port = served
    assert call(port, "/api/brain", {"verb": "add", "text": "I am learning Excel pivot tables"})[0] == 200
    kept = [m for m in app.state()["memories"] if m["text"] == "I am learning Excel pivot tables"]
    assert kept and kept[0]["scope"] == "durable" and kept[0]["origin"] == "user_stated"
    status, body = call(port, "/api/brain", {"verb": "add", "text": "my password is hunter2-Secret!"})
    assert status == 200 and json.loads(body)["text"] == "not kept: it looks private, or is too long"
    assert not any("hunter2" in m["text"] for m in app.state()["memories"])
    for bad in ("", "   ", 5, None):
        assert call(port, "/api/brain", {"verb": "add", "text": bad})[0] == 400


def test_no_offer_when_the_reply_already_asks_or_already_cites(served):
    """Round 2 (first-timer): two questions under one reply made "yes"
    ambiguous, and a research offer under an answer that already gave web
    sources read as nonsense. Either way no offer is made."""

    app, _port = served

    def reply_with(text):
        def discuss(message, **_kw):
            app.ws.suggestion = "research"
            return text
        app.ws.discuss = discuss

    reply_with("Here are the steps. Would you like me to explain step 2?")
    app.handle("say", {"text": "how do I file"})
    assert app.state()["suggest"] == ""
    reply_with("See https://www.irs.gov/forms for the form.")
    app.handle("say", {"text": "which form"})
    assert app.state()["suggest"] == ""
    reply_with("The fee depends on your state.")
    app.handle("say", {"text": "what is the fee"})
    assert app.state()["suggest"] == "research"
    # The person's "yes" shows in the chat before the job it starts.
    said = []
    app.ws._say = lambda role, text: said.append((role, text))
    app.ws.research = lambda q, **_kw: "answer"
    app.handle("say", {"text": "yes"})
    assert said == [("user", "yes")]


def test_a_yes_to_a_plan_offer_only_drafts_the_plan(served):
    app, _port = served
    drafted, acted = [], []
    app.ws.discuss = lambda m, **_k: setattr(app.ws, "suggestion", "plan") or "Here is how."
    app.ws.make_plan = lambda *a, **k: drafted.append(1) or object()
    real = app.handle

    def handle(action, body):
        if action in ("teach", "act", "act_run", "guide"):
            acted.append(action)
        return real(action, body)

    app.handle = handle
    app.handle("say", {"text": "add page numbers in Word"})
    assert app.handle("say", {"text": "ok do it"}) == {"did": "plan"}
    assert drafted == [1] and acted == []


def test_a_note_is_not_kept_while_remembering_is_off(served):
    app, port = served
    call(port, "/api/brain", {"verb": "pause"})
    status, body = call(port, "/api/brain", {"verb": "add", "text": "I like short steps"})
    assert status == 200 and json.loads(body)["text"] == "not kept: remembering is off"
    assert app.state()["memories"] == []


def test_laughter_is_not_a_yes():
    from ghostcursor.workspace.app import _plain_yes

    assert not _plain_yes("ha") and not _plain_yes("haha")


def test_a_yes_never_reaches_back_to_an_older_message(served):
    """The offer belongs to the message it was made on and is used once: a
    later offer that did not come from a chat reply (no message behind it)
    is never answered with research on an older message, or on nothing."""

    app, _port = served
    asked = []
    app.ws.research = lambda q, **_k: asked.append(q) or "answer"

    def discuss(message, **_kw):
        app.ws.suggestion = "research" if message == "the fee for a licence" else ""
        return "Depends on the state."

    app.ws.discuss = discuss
    app.handle("say", {"text": "the fee for a licence"})
    app.handle("say", {"text": "hello"})  # no offer on this one
    app.ws.suggestion = "research"  # an offer with no chat message behind it
    app.handle("say", {"text": "yes"})
    assert asked == []


def test_a_scan_being_read_says_its_page_and_can_be_stopped(served, monkeypatch):
    import base64
    import time

    from ghostcursor.workspace import documents

    def slow(name, data, *, progress, cancelled):
        progress(2, 5)
        until = time.monotonic() + 8
        while not cancelled() and time.monotonic() < until:
            time.sleep(0.01)
        raise ValueError("Stopped reading." if cancelled() else "never stopped")

    monkeypatch.setattr(documents, "text_of", slow)
    app, port = served
    got = []
    body = {"name": "a.pdf", "data": base64.b64encode(b"x").decode(), "reading": "r1"}
    reader = threading.Thread(target=lambda: got.append(call(port, "/api/file_text", body)))
    reader.start()
    until = time.monotonic() + 5
    while (seen := json.loads(call(port, "/api/reading", {"reading": "r1"})[1])) != {"page": 2, "pages": 5}:
        assert time.monotonic() < until, seen
    call(port, "/api/reading", {"reading": "another", "stop": True})
    assert reader.is_alive()
    call(port, "/api/reading", {"reading": "r1", "stop": True})
    reader.join(5)
    assert got[0][0] == 400 and b"Stopped reading" in got[0][1] and app.readings == {}


def test_a_scan_can_be_stopped_and_an_offer_kept_while_orbyn_is_busy(served):
    app, port = served
    stop = threading.Event()
    app.readings["r1"], app.ws.suggestion = ([2, 5], stop), "research"
    app.busy = "Thinking"
    try:
        status, body = call(port, "/api/reading", {"reading": "r1", "stop": True})
    finally:
        app.busy = ""
    assert (status, json.loads(body)) == (200, {"page": 2, "pages": 5}) and stop.is_set()
    assert app.ws.suggestion == "research"


def test_the_module_run_as_a_program_has_every_name_it_uses():
    """``python -m``: nothing may be defined after main() is called."""

    source = Path(appmod.__file__).read_text(encoding="utf-8")
    assert source.rstrip().endswith("sys.exit(main())")


def test_stop_inside_a_research_part_keeps_the_finished_ones(monkeypatch):
    from concurrent.futures import CancelledError

    from ghostcursor.workspace import research

    def one(sub, g, **kw):
        if sub == "two":
            raise CancelledError()
        return sub, None

    monkeypatch.setattr(research, "plan_research", lambda q, g, **k: ("one", "two"))
    monkeypatch.setattr(research, "research", one)
    assert research.deep_research("q", object()).graphs == ("one",)
    monkeypatch.setattr(research, "plan_research", lambda q, g, **k: ("two",))
    with pytest.raises(CancelledError):
        research.deep_research("q", object())


@pytest.mark.interactive
def test_the_card_offers_to_open_a_closed_app_and_a_spoken_command_is_done(served, monkeypatch):
    """D215: the app the goal names is chosen though it is not open, and what
    the microphone hears as a command goes the Do it way, a draft does not."""

    playwright = pytest.importorskip("playwright.sync_api")
    from types import SimpleNamespace as NS

    from ghostcursor.workspace import commands

    app, port = served
    ran, started, heard = [], [], ["open Word", "tidy my photos"]
    monkeypatch.setattr(commands, "installed", lambda: {"Word": "Office.WORD"})
    monkeypatch.setattr(commands, "windows", lambda: [NS(hwnd=5, executable="msedge.exe", title="Netflix - Microsoft Edge")])
    monkeypatch.setattr(commands, "run", lambda found, **_k: ran.append(found[0].name) or "Opened Word.")
    real = app.handle

    def handle(action, body):
        if action == "act":
            started.append(body)
            return {"result": "ok"}
        if action == "voice":
            draft = heard.pop(0)
            return {"draft": draft, "command": bool(app._commands(draft, do_it=True))}
        return real(action, body)

    monkeypatch.setattr(app, "handle", handle)
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 500, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#chat")
            page.get_by_role("textbox", name="Message").fill("add page numbers in Word")
            page.locator("#doBtn").click()
            pick = page.locator("#tab-plan select").first
            playwright.expect(pick).to_have_value("open|Word")
            assert "Word (Orbyn opens it)" in pick.inner_text()
            assert started == []  # the steps still wait for the person
            page.locator("#tab-plan").get_by_role("button", name="Do it for me").first.click()
            page.wait_for_timeout(1000)
            assert started and started[0]["open"] == "Word" and "windows" not in started[0]

            page.locator("#voiceBtn").click()
            page.get_by_text("Opened Word.").first.wait_for()
            assert ran == ["Word"]
            page.locator("#voiceBtn").click()
            playwright.expect(page.locator("#input")).to_have_value("tidy my photos")
            assert ran == ["Word"]
        finally:
            edge.close()


@pytest.mark.interactive
def test_projects_are_connected_opened_and_kept_private_from_the_page(served, monkeypatch, tmp_path):
    """D216: add the folder, press a project, see where it was left off."""

    playwright = pytest.importorskip("playwright.sync_api")
    from ghostcursor import settings
    from ghostcursor.harness import act
    from ghostcursor.workspace import claude_code, projects

    work = tmp_path / "work"
    (work / "MarketHub").mkdir(parents=True)
    (work / "MarketHub" / "README.md").write_text("# M\n\nStock research for one person.\n", encoding="utf-8")
    (work / "MarketHub" / "TODO.md").write_text("- [ ] add charts\n", encoding="utf-8")
    opened, folders, private = [], [], []
    monkeypatch.setattr(settings, "project_folders", lambda *a: list(folders))
    monkeypatch.setattr(settings, "set_project_folders", lambda f, *a: folders.__setitem__(slice(None), f))
    monkeypatch.setattr(settings, "private_projects", lambda *a: list(private))
    monkeypatch.setattr(settings, "set_private_project", lambda name, on: private.append(name))
    monkeypatch.setattr(projects, "suggested_folder", lambda: str(work))
    monkeypatch.setattr(act, "open_project", lambda path, editor=True: opened.append(path.name) or "VS Code")
    asked = []
    monkeypatch.setattr(act, "_claude", lambda: "claude.exe")
    monkeypatch.setattr(claude_code.Run, "say", lambda run, text: asked.append((run.project, text)) or True)
    _, port = served
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 500, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#chat")
            page.get_by_role("button", name="Connect your projects").click()
            assert folders == []  # suggested, never added by itself
            page.get_by_role("button", name="Add folder").click()
            page.get_by_role("button", name="Open MarketHub", exact=True).wait_for()
            page.keyboard.press("Escape")
            page.get_by_role("region", name="Your projects").get_by_role("button", name="MarketHub").click()
            page.get_by_text("add charts").wait_for()
            assert opened == ["MarketHub"] and page.locator("#aboutProj").inner_text().startswith("About")
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.get_by_role("button", name="Work on it with Claude Code").click()
            page.locator("#askInput").fill("add a price chart")
            page.get_by_role("button", name="Start", exact=True).click()
            page.get_by_text("Claude Code is working in MarketHub").wait_for()
            assert asked == [("MarketHub", "add a price chart")]
            page.evaluate("openProjects()")
            page.get_by_role("button", name="Keep MarketHub private").click()
            page.get_by_text("A new chat was started").wait_for()
            assert private == ["MarketHub"] and page.get_by_text("add charts").count() == 0
        finally:
            edge.close()
            projects._seen["roots"] = None


@pytest.mark.interactive
def test_claude_code_is_watched_answered_and_judged_on_the_page(served, monkeypatch, tmp_path):
    """D218: each request is read and pressed; a new one is not pressed by accident."""

    playwright = pytest.importorskip("playwright.sync_api")
    from ghostcursor import settings
    from ghostcursor.harness import act
    from ghostcursor.workspace import claude_code
    import os

    from tests.test_claude_code import Program

    (tmp_path / "work" / "MarketHub").mkdir(parents=True)
    monkeypatch.setattr(settings, "project_folders", lambda *a: [str(tmp_path / "work")])
    monkeypatch.setattr(settings, "private_projects", lambda *a: [])
    monkeypatch.setattr(settings, "local_only", lambda *a: False)
    monkeypatch.setattr(act, "_claude", lambda: "claude.exe")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))

    def script(p):
        p.start()
        p.does("Read", {"file_path": "chart.py"}, "x")
        p.ask("Bash", {"command": "rm -rf build <b>now</b>"})
        p.ask("Bash", {"command": "pytest -q"}, rid="r2")
        p.replies = [p.read(), p.read()]
        p.ask("AskUserQuestion", {"questions": [{"question": "Which colour?", "multiSelect": False, "options": [{"label": "Red", "description": "Like the logo"}, {"label": "Blue", "description": "Calm"}]}]}, rid="r3")
        p.replies.append(p.read())
        p.does("Edit", {"file_path": "chart.py"}, "ok")
        p.does("Bash", {"command": "pytest -q"}, "2 failed, 3 passed")
        p.end("I added the chart in blue. All tests pass.")

    programs = []

    def spawn(*a, **k):
        programs.append(Program(script))
        return programs[-1](*a, **k)

    app, port = served
    monkeypatch.setattr(claude_code, "end_tree", lambda p: p.kill())
    real = claude_code.Run.__init__
    monkeypatch.setattr(claude_code.Run, "__init__", lambda self, *a, **k: real(self, *a, spawn=spawn, **k))
    monkeypatch.setattr(app.ws, "judge_work", lambda *a, **k: {"verdict": "done", "why": "The chart was added.", "next": ""})
    shots = os.environ.get("ORBYN_SHOTS")
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 500, "height": 800})

            def shot(name):
                if shots:
                    page.screenshot(path=f"{shots}/{name}.png")

            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#chat")
            page.locator("#input").fill("work on MarketHub with claude code and add a chart")
            page.keyboard.press("Enter")
            card = page.get_by_role("region", name="Claude Code")
            card.get_by_text("Is this your own project").wait_for()
            shot("trust")
            assert programs == []
            card.get_by_role("button", name="Yes, start").click()
            card.get_by_text("rm -rf build <b>now</b>").wait_for()
            allow = card.get_by_role("button", name="Allow", exact=True)
            card.get_by_text("Read this one closely").wait_for()
            shot("ask")
            allow.click()  # waits until it can be pressed
            card.get_by_text("pytest -q", exact=True).wait_for()
            assert allow.is_disabled() and len(app.claude._waiting) == 1  # the next one cannot be hit by a double press
            allow.click()
            card.get_by_role("button", name="Answer").click()
            page.get_by_text("Answer each question first").wait_for()
            card.get_by_label("Blue").check()
            shot("question")
            card.get_by_role("button", name="Answer").click()
            card.get_by_role("heading", name="Partly done").wait_for()
            shot("end")
            assert [r["response"]["request_id"] for r in programs[0].replies] == ["r1", "r2", "r3"]
            assert programs[0].replies[2]["response"]["response"]["updatedInput"]["answers"] == {"Which colour?": "Blue"}
            card.get_by_text("Last test run failed", exact=True).wait_for()
            assert page.get_by_text("I added the chart in blue").count() == 1  # said once, on the card
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            card.get_by_role("button", name="Use this").click()
            box = card.get_by_label("Tell Claude Code what to do next")
            playwright.expect(box).to_have_value("The last test run failed. Fix that and run the tests again.")
            assert len(programs) == 1  # Orbyn's own words wait for the person's Send
            card.get_by_role("button", name="Send").click()
            card.get_by_role("button", name="Stop").click()
            card.get_by_role("heading", name="Stopped").wait_for()
            assert len(programs) == 2 and "--resume" in programs[1].args
            card.get_by_role("button", name="Close").click()
            page.get_by_text("Claude Code in MarketHub: Stopped.").wait_for()
        finally:
            edge.close()
