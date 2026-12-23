"""D208: one test per finding of the 23 Dec code review."""

from __future__ import annotations

import dataclasses
import datetime
import json
import threading
import time
from types import SimpleNamespace

import pytest

from ghostcursor import policy, redact, settings, voice
from ghostcursor.harness import act
from ghostcursor.harness.teach import ACT_SETTLE_S, CHECK_WAIT_S, UNSEEN, Phase
from ghostcursor.providers import ExpectedChange as E
from ghostcursor.providers import PlanStep, TeachPlan
from ghostcursor.providers.schemas import Choice
from ghostcursor.settings import identity_terms  # the real one: conftest replaces it
from ghostcursor.workspace import agents, convert, handoff, mcp_client, task_skills, team, worksheets
from ghostcursor.workspace import app as appmod
from ghostcursor.workspace.brain import Brain
from ghostcursor.workspace.knowledge import Knowledge
from tests.test_harness_act import _c, _choice, _frame, _nothing_held, _session  # noqa: F401
from tests.test_run_history import _app
from tests.test_team_enterprise import _brain, _policy, owner  # noqa: F401
from tests.test_workspace_app import served  # noqa: F401
from tests.test_workspace_handoff import _ws


# --- Act ---------------------------------------------------------------------


def _no_change_seen():
    """One acted step whose change is not seen; Jev would say "no" for sure."""

    session, done, clock = _session([PlanStep("Click Insert", E.CHOSEN_STATE_CHANGES)], [_choice("c1")])
    asked = []
    session.gateway.judge = lambda env, qs, **k: asked.append(1) or {"happened": Choice("no", {"no": 0.95, "yes": 0.05})}
    frame = _frame([_c(1, state="selected=0")])
    session.tick(frame)
    clock.now = 10.0
    session.tick(dataclasses.replace(frame, at=9.9), confirm=True)
    assert done == [("click", "Insert")]
    return session, done, clock, asked, frame


@pytest.mark.parametrize(
    "stale",
    [{"at": 9.9}, {"at": 12.2, "began": 9.9}, {"at": 12.0, "incomplete": ("w1",)}],
)
def test_a_look_from_before_the_click_never_asks_for_a_second_one(stale):
    session, done, clock, asked, frame = _no_change_seen()
    clock.now = 10.0 + ACT_SETTLE_S + 0.3
    session.tick(dataclasses.replace(frame, **stale))
    assert not asked and session.completed == []  # waits for a newer look
    clock.now = 10.0 + CHECK_WAIT_S + 0.1
    session.tick(dataclasses.replace(frame, **stale))
    assert not asked and session.completed == [(1, UNSEEN)] and len(done) == 1  # goes on, and says so


def test_a_look_from_after_the_click_is_judged():
    session, _, clock, asked, frame = _no_change_seen()
    clock.now = 10.0 + ACT_SETTLE_S + 0.3
    shown = session.tick(dataclasses.replace(frame, at=12.2, began=10.1))
    assert asked and shown.phase is Phase.CHOOSING


def test_only_a_step_refused_before_any_input_is_not_done(monkeypatch):
    """The real run: whether something was pressed is counted where input is
    made, not guessed from the kind of refusal."""

    from ghostcursor.harness import teach_live
    from tests import test_act_takeover as takeover

    def run(perform):
        notes, real = [], teach_live.run_model_teach
        with monkeypatch.context() as m:
            m.setattr(
                teach_live,
                "run_model_teach",
                lambda *a, **k: real(*a, **k, before_act=notes.append, not_done=lambda n: notes.append(-n)),
            )
            build = takeover._real_session_run
            real_set = m.setattr

            def after_double(target, name=None, *rest, **kw):  # the helper's own double loses to ours
                if name == "_live_perform":
                    rest = (perform,)
                return real_set(target, name, *rest, **kw)

            build(SimpleNamespace(setattr=after_double), lambda phase, pos: None)
        return notes

    def refused(*a, **k):
        raise PermissionError("not allowed here")

    def half_done(*a, **k):
        act._count_input()
        raise PermissionError("focus moved to another window, so nothing was typed")

    assert run(refused) == [1, -1]
    assert run(half_done) == [1]


def test_input_is_counted_where_it_is_made(monkeypatch):
    monkeypatch.setattr(act, "_user32", SimpleNamespace(SendInput=lambda n, *a: 0))
    before = act.inputs_sent()
    act._send([])
    assert act.inputs_sent() == before
    with pytest.raises(OSError):
        act._send(act.chord_events("ctrl+c"))  # may have been sent in part
    assert act.inputs_sent() == before + 1

    def refuses():
        raise RuntimeError("no")

    with pytest.raises(PermissionError):
        act.press_without_mouse(7, None, find=lambda w, t: refuses, escape=lambda: False, held=lambda: False)
    assert act.inputs_sent() == before + 2
    assert not act.press_without_mouse(7, None, find=lambda w, t: None, escape=lambda: False, held=lambda: False)
    assert act.inputs_sent() == before + 2


def test_the_page_keeps_the_enter_guard():
    """Seen in a browser below; here so that the everyday lane notices too."""

    page = appmod.Path(appmod.__file__).with_name("app.html").read_text(encoding="utf-8")
    assert 'e.key === "Enter" && !own && ' in page and page.count('api("signal")') <= 2


@pytest.mark.interactive
def test_enter_on_stop_never_approves(served, monkeypatch):  # noqa: F811
    playwright = pytest.importorskip("playwright.sync_api")
    app, port = served
    got = []
    real = app.handle
    monkeypatch.setattr(app, "handle", lambda a, b: got.append(a) or ({} if a in ("signal", "stop") else real(a, b)))
    app.busy = "Acting"
    with playwright.sync_playwright() as browser:
        edge = browser.chromium.launch(executable_path=str(appmod.EDGE), headless=True)
        try:
            page = edge.new_page(viewport={"width": 500, "height": 800})
            page.goto(f"http://127.0.0.1:{port}/?t=secret-token#work")
            stop = page.locator("button:visible", has_text="Stop").first
            stop.wait_for()
            stop.focus()
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            assert "signal" not in got and "stop" in got
            page.evaluate("document.activeElement.blur()")
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            assert got.count("signal") == 1  # Enter still approves from the page itself
        finally:
            app.busy = ""
            edge.close()


# --- what leaves -------------------------------------------------------------


@pytest.fixture
def private(monkeypatch):
    monkeypatch.setattr(settings, "private_terms", lambda *a: ("Orion",))


def test_private_words_stay_out_of_a_handoff(private, tmp_path):
    ws = _ws(tmp_path, "s")
    ws.discuss("Bill Orion for March")
    ws.make_plan()
    ws._propose(TeachPlan((PlanStep("Open the Orion folder", E.CHOSEN_STATE_CHANGES, "type", "March"),)))
    assert "orion" not in handoff.export(ws, "Asha").casefold()
    for said, typed in (("Fill it in", "for Orion"), ("Fill it in", "to bob@acme.com"), ("Click \u201cOrion\u201d", "")):
        # a mask would be typed, or looked for
        ws._propose(TeachPlan((PlanStep(said, E.CHOSEN_STATE_CHANGES, "type" if typed else "click", typed),)))
        with pytest.raises(ValueError, match="step 1 types or names something private"):
            handoff.export(ws, "Asha")


def test_only_steps_of_this_plan_count_as_done(tmp_path):
    ws = _ws(tmp_path, "s")
    ws.discuss("Build the deck")
    ws.make_plan()
    ws.record_teach(1, [(1, "you confirmed")], 0)
    assert json.loads(handoff.export(ws, "A"))["done"] == [1]
    ws._propose(ws.plan)  # a new revision: nothing of it is done yet
    assert json.loads(handoff.export(ws, "A"))["done"] == []


def test_private_words_stay_out_of_the_exported_brief(private, tmp_path):
    ws = _ws(tmp_path, "orion")
    ws.discuss("Bill Orion for March")
    ws.make_plan()
    text = ws.export_md()
    assert "orion" not in text.casefold() and "March" in text


def test_a_private_brain_name_is_no_file_name(private):
    assert appmod._shown_scope("orion-billing") == "my" and appmod._shown_scope("default") == "default"
    import inspect

    source = inspect.getsource(appmod.App)
    assert 'f"{ws.kb_scope}.' not in source and "ws.kb_scope.lower()" not in source


def test_speech_models_obey_the_provider_list(monkeypatch, tmp_path):
    from ghostcursor import listen_kws

    monkeypatch.setattr(policy, "allowed_providers", lambda: {"jev"})
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: pytest.fail("downloaded"))
    with pytest.raises(RuntimeError, match="by hand"):
        listen_kws._download("https://github.com/x", tmp_path / "x")
    import inspect

    from ghostcursor import listen

    assert 'policy.allows("huggingface")' in inspect.getsource(listen)


def test_a_pc_without_a_name_hides_no_everyday_words(monkeypatch):
    import winreg

    def names(value):
        monkeypatch.setattr(winreg, "OpenKey", lambda *a, **k: __import__("contextlib").nullcontext(1))
        monkeypatch.setattr(winreg, "QueryValueEx", lambda *a: (value, 1))
        return identity_terms()

    assert not names("Windows User") and not names("Admin")
    assert "Asha Rao" in names("Asha Rao")


def test_dates_are_no_phone_numbers():
    text = "Due 2027-03-31, open 2026-12-24 2027-01-02, call +1 555 010 9999 2027-03-31"
    hidden = redact.scrub(text)[0]
    assert all(d in hidden for d in ("2027-03-31,", "2026-12-24 2027-01-02")) and "9999" not in hidden
    assert "[PHONE_1]" in redact.scrub("+91 98765 43210")[0]
    assert redact.scrub("at 2027-03-31 14:30")[0] == "at 2027-03-31 14:30"
    for hide in ("ring 2027-93-31 00", "+82 10-2012-11-20", "+49 30 2012-10-12", "0171 2012-10-12", "Born on 1985-03-12", "DOB: 1985-03-12", "2027-03-31 0171"):
        assert "[PHONE_1]" in redact.scrub(hide)[0], hide


# --- team and Brain ----------------------------------------------------------


def test_a_changed_number_or_a_not_is_a_new_fact(tmp_path):
    k = _brain(tmp_path, "b", "Refunds over $500 need a manager to approve them first in the finance app")
    said = [
        "Refunds over $900 need a manager to approve them first in the finance app",
        "Refunds over $500 do not need a manager to approve them first in the finance app",
        "Refunds over $500 need a manager to approve them first in the finance app.",
    ]
    assert [did for did, _ in k.ingest(said, source="x", scope="default")] == ["added", "added", "duplicate"]


def test_what_the_owner_withdraws_leaves_the_team(owner, tmp_path):  # noqa: F811
    plan = TeachPlan((PlanStep("Click New invoice", E.CHOSEN_STATE_CHANGES),))
    mine, theirs, at_owner, at_staff = (tmp_path / n for n in ("os", "ss", "oa", "sa"))
    brain, staff = _brain(tmp_path, "b", "Invoices go out on Friday to every client"), Knowledge(tmp_path / "s.sqlite")
    spec = agents.AgentSpec(
        name="biller", description="Bills", goal_template="Bill them", apps=(), skills=(), deny=("delete",), max_steps=5
    )
    for name in ("keep", "drop"):
        task_skills.save_skill(name, plan, dest_dir=mine)
    agents.save(at_owner, spec)
    task_skills.save_skill("own", plan, dest_dir=theirs)
    agents.save(at_staff, dataclasses.replace(spec, name="team-mine"))  # made here, not by the owner

    def round_trip():
        team.publish(brain, scope="default", skills_dir=mine, agents_root=at_owner, key_lookup=owner.store.get)
        team.sync(staff, skills_dir=theirs, agents_root=at_staff)
        return task_skills.list_skills(dest_dir=theirs), [s.name for s in agents.list_specs(at_staff)]

    agents.save(at_owner, dataclasses.replace(spec, name="mine"))  # sent as "team-mine" too
    agents.save(at_staff, dataclasses.replace(spec, name="team-mine", description="My own"))
    skills, specs = round_trip()
    assert agents.load(at_staff, "team-mine").description == "My own"  # theirs, not replaced
    agents.add_note(at_staff, "team-biller", "Ask before the 5th")
    agents.delete(at_owner, "mine")
    assert len(skills) == 3 and len(specs) == 2 and not any(s.startswith(".") for s in skills)
    task_skills.delete_skill("drop", dest_dir=mine)
    agents.delete(at_owner, "biller")
    skills, specs = round_trip()
    assert len(skills) == 2 and "own" in skills and not any("drop" in s for s in skills)
    assert specs == ["team-mine"] and "Ask before the 5th" in str(agents.notes(at_staff, "team-biller"))


def test_a_rule_the_owner_rewords_arrives_and_the_old_one_goes(owner, tmp_path):  # noqa: F811
    old = "Every invoice over the limit goes to the finance lead before it is sent to a client"
    new = old.replace("lead", "director")
    brain, staff = _brain(tmp_path, "b", old), Knowledge(tmp_path / "s.sqlite")

    def round_trip():
        team.publish(brain, scope="default", skills_dir=tmp_path / "o", key_lookup=owner.store.get)
        team.sync(staff, skills_dir=tmp_path / "s")
        return [f.text for f in staff.list(scope=team.TEAM_SCOPE) if f.status != "retired"]

    assert round_trip() == [old]
    for fact in brain.list(scope="default"):
        brain.retire(fact.fid)
    brain.approve(brain.add_candidate(new, source="owner", scope="default").fid)
    assert round_trip() == [new]


def test_erasing_the_brain_leaves_remembering_off(tmp_path):
    brain = Brain(tmp_path / "b.sqlite")
    brain.pause()
    brain.erase_all()
    assert brain.paused


def test_a_note_in_any_script_is_kept_and_found(tmp_path):
    brain = Brain(tmp_path / "b.sqlite")
    for note, word in (("मेरी रिपोर्ट शुक्रवार को जाती है", "रिपोर्ट"), ("Отчёт по пятницам", "отчёт"), ("请用中文写报告", "请用中文写报告")):
        assert brain.remember("fact", note, origin="user_stated", confidence=1.0, user_turn=note).scope == "durable"
        assert [m.text for m in brain.search(word)] == [note]


def test_a_full_job_inbox_is_read_again(tmp_path):
    app = _app(tmp_path)
    try:
        row = {"question": "q", "answer": "रि" * 12_000, "state": "finished", "created": 1.0, "ended": 2.0, "routine": "", "pinned": False, "archived": False}
        app.background_jobs[:] = [{**row, "id": f"{n:016x}"} for n in range(20)]
        app._save_background_jobs()
        assert app.job_path.stat().st_size > 1024 * 1024 and len(app._load_background_jobs()) == 20
    finally:
        app.close()


# --- Stop --------------------------------------------------------------------


@pytest.mark.parametrize("action, body", [("plan", {}), ("ideate", {}), ("research", {"text": "why"})])
def test_stop_reaches_the_long_answers(tmp_path, monkeypatch, action, body):
    from concurrent.futures import CancelledError

    app, asked = _app(tmp_path), threading.Event()

    def wait(*a, cancelled, **k):
        asked.set()
        end = time.monotonic() + 5
        while not cancelled():
            assert time.monotonic() < end, "Stop never arrived"
            time.sleep(0.01)
        if action == "research":
            raise CancelledError
        return None if action == "plan" else ()

    monkeypatch.setattr(app.ws, {"plan": "make_plan", "ideate": "ideate", "research": "research"}[action], wait)
    try:
        threading.Thread(target=lambda: asked.wait(5) and app.stop.set(), daemon=True).start()
        with pytest.raises(ValueError, match="Stopped"):
            app.handle(action, body)
    finally:
        app.close()


# --- files, voice, tools -----------------------------------------------------


def test_one_item_needed_on_two_dates_is_two_orders():
    out = worksheets.supply(
        {"buffer": "0"},
        "item,supplier,lead weeks,needed by,price\nValve,A,2,2027-03-01,10\nValve,A,2,2027-09-01,10\n",
        today=datetime.date(2026, 12, 23),
    )
    assert "2 item(s)" in out and "2027-03-01" in out and "2027-09-01" in out
    assert out.count("one delay stops you: Valve.") == 1


@pytest.mark.parametrize(
    "said, written",
    [
        ("in twenty twenty seven", "in twenty twenty seven"),
        ("code five six seven", "code five six seven"),
        ("twenty seven boxes", "27 boxes"),
        ("one hundred and five", "105"),
        ("two thousand twenty seven", "2027"),
    ],
)
def test_numbers_are_added_up_only_when_said_as_one(said, written):
    assert voice.apply_numbers(said) == written


def test_repeated_digits_are_no_stutter():
    assert voice.strip_fillers("call 555 555 1234") == "call 555 555 1234"
    assert voice.strip_fillers("room five five") == "room five five"
    assert voice.strip_fillers("the the plan") == "the plan"


def test_web_subtitles_of_every_usual_shape():
    text = "\ufeffWEBVTT\n\nintro\n00:01.000 --> 00:02.500 align:start\nHello\n\n2\n01:00:03.000 --> 01:00:04.000\nWorld\n"
    assert convert._parse_cues(text) == [
        ("00:00:01,000", "00:00:02,500", "Hello"),
        ("01:00:03,000", "01:00:04,000", "World"),
    ]


def test_long_lines_wrap_in_the_pdf(tmp_path):
    pytest.importorskip("reportlab")
    from pypdf import PdfReader

    words = [f"word{n}" for n in range(200)]
    (tmp_path / "a.txt").write_text(" ".join(words) + "\n" + "x" * 300, encoding="utf-8")
    text = PdfReader(str(convert.text_to_pdf(tmp_path / "a.txt", dest_dir=tmp_path))).pages[0].extract_text()
    assert set(words) <= set(text.split()) and text.count("x") == 300


def test_quotes_inside_a_tool_command(monkeypatch, tmp_path):
    monkeypatch.setattr(mcp_client, "_path", lambda: tmp_path / "s.json")
    mcp_client.add_server("files", r'"C:\My Tools\run.exe" --root="C:\My Docs" -v')
    assert mcp_client.servers()[0]["command"] == [r"C:\My Tools\run.exe", r"--root=C:\My Docs", "-v"]
