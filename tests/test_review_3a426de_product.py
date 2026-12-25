"""D210: the product findings of the review of 3a426de, one check each."""

from __future__ import annotations

import datetime as dt
import json

import pytest

from ghostcursor import brief, redact
from ghostcursor.providers import ProviderError
from ghostcursor.providers.envelope import Tainted, whole
from ghostcursor.workspace.brain import Brain
from ghostcursor.workspace.session import NEW_CHAT, Workspace, _best_within, relevant
from tests.test_workspace_session import FakeGateway


@pytest.fixture
def ws(tmp_path):
    brain = Brain(tmp_path / "brain.sqlite")
    yield Workspace("work", FakeGateway(), brain, root=tmp_path / "briefs")
    brain.close()


# --- chat -----------------------------------------------------------------------


def test_the_plan_is_for_the_message_it_was_offered_on(ws):
    ws._say("user", "Add page numbers in Word")
    ws._say("user", "Now make a chart in Excel")
    assert ws.goal == "Add page numbers in Word"
    assert ws._wanted()["latest_request"] == "Now make a chart in Excel"
    ws.work_on("Now make a chart in Excel")
    assert ws._wanted() == {"goal": "Now make a chart in Excel"}


def test_new_chat_leaves_nothing_of_the_old_one(ws):
    from ghostcursor.providers import Budget

    ws.gateway.budget = Budget(max_requests=2, used=2)
    ws.checkpoint, ws.checkpoint_failed_at = (12, "old chat"), 12
    ws.active_deny, ws.focus = ("Send",), "old goal"
    ws.new_chat()
    assert ws.checkpoint == (0, "") and ws.checkpoint_failed_at == -1
    assert ws.active_deny == () and ws.goal == "" and ws.gateway.budget.used == 0
    assert ws.all_turns[-1].text == NEW_CHAT


def test_a_long_message_is_sent_whole(ws):
    text = "word " * 200 + "the end"
    ws._say("user", text)
    sent = ws._context("anything")["conversation"][0]["text"]
    assert " ".join(t.text for t in sent).endswith("the end")
    assert isinstance(whole("x", "short"), Tainted)


def test_the_best_matches_are_kept_not_the_worst():
    from types import SimpleNamespace as S

    items = [S(text="best " * 40), S(text="good " * 40), S(text="weak " * 40)]
    assert _best_within(items, 60)[0].text.startswith("best")


def test_a_saved_agent_is_no_longer_offered(ws, monkeypatch):
    from types import SimpleNamespace

    from ghostcursor.workspace import agents

    monkeypatch.setattr(agents, "save", lambda root, spec: None)
    ws.draft_agent = SimpleNamespace(name="a")
    ws.save_agent()
    assert ws.draft_agent is None


@pytest.mark.parametrize(
    "question, answer",
    [("जुर्माना कितना है", "जुर्माना पाँच सौ रुपये है"), ("违约金是多少", "合同的违约金是五千元")],
)
def test_passages_are_found_in_other_scripts(question, answer):
    filler = "\n\n".join(f"Paragraph {n} about something else entirely." for n in range(60))
    assert answer in relevant(filler + "\n\n" + answer, question, 400)


def test_a_full_chat_goes_on_and_nothing_is_lost(tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "MAX_BRIEF_BYTES", 2000)
    for n in range(60):
        brief.append_turn(tmp_path, "t", "user", f"message {n} " + "x" * 40)
    said = {t.text.split(" x")[0] for p in tmp_path.glob("*.md") for t in brief.load_brief(p).turns}
    assert said == {f"message {n}" for n in range(60)}
    assert brief.load_brief(brief.brief_path(tmp_path, "t")).turns[-1].text.startswith("message 59")


# --- voice ----------------------------------------------------------------------


def test_the_wake_word_keeps_the_request_as_said():
    from ghostcursor.listen import wake_match

    assert wake_match("Hey bro, add $40 to Zoé's Q3 sheet.") == "add $40 to Zoé's Q3 sheet"
    assert wake_match("hey brothers of mine") is None


def test_and_joins_only_a_scale():
    from ghostcursor.voice import apply_numbers

    assert "17" not in apply_numbers("steps eight and nine")
    assert apply_numbers("two hundred and five files") == "205 files"


# --- dates and numbers ------------------------------------------------------------


@pytest.mark.parametrize("text", ["due 2027-03-31 14:00", "2027-03-31 - 2027-04-02", "am 31.03.2027 14:00"])
def test_a_date_with_its_hour_is_sent(text):
    assert Tainted.of("t", text).text == text


def test_a_phone_number_is_still_hidden():
    assert "[number]" in Tainted.of("t", "call +1 415 555 0100 22").text


def test_a_card_followed_by_its_date_is_hidden():
    shown, hidden = redact.scrub("4111 1111 1111 1111 12/27")
    assert "4111" not in shown and redact.rehydrate(shown, hidden) == "4111 1111 1111 1111 12/27"


def test_a_hidden_value_holding_another_comes_back_whole():
    assert redact.rehydrate("[KEY_1]", {"[EMAIL_1]": "a@b.io", "[KEY_1]": "[EMAIL_1]:pw"}) == "a@b.io:pw"


def test_twelve_comma_five_is_not_a_hundred_and_twenty_five():
    from ghostcursor.workspace.worksheets import number

    assert number("$1,200.50", "x") == 1200.5 and number("1,20,000", "x") == 120000
    with pytest.raises(ValueError, match="point"):
        number("12,5", "x")


def test_another_currency_is_a_difference():
    from ghostcursor.workspace.packet import _report, same

    assert same("€2,400") != same("$2,400") and same("€2,400") == same("2400 EUR")
    docs = [("a", "x"), ("b", "y")]
    assert "DIFFERENT" in _report(docs, {"f1": "price"}, {"f1": [["€2,400"], ["$2,400"]]}, set())
    assert "DIFFERENT" not in _report(docs, {"f1": "price"}, {"f1": [["€2,400"], ["2400"]]}, set())
    assert "DIFFERENT" in _report(docs, {"f1": "days"}, {"f1": [["5 days"], ["5"]]}, set())


# --- cases ----------------------------------------------------------------------


def test_the_right_paper_is_named_for_a_hidden_value():
    from ghostcursor.providers.envelope import tainted_chunks
    from ghostcursor.workspace.cases import together, where

    docs = [{"name": "a.txt", "text": "Contact ann@one.example"}, {"name": "b.txt", "text": "Contact bob@two.example"}]
    sent = tainted_chunks("papers", together(docs)[0])[0]
    quotes = [part for part in sent.replace("Paper 2.", "|").replace("Paper 1.", "").split("|")]
    assert [where(docs, q.strip()) for q in quotes] in (["a.txt", "b.txt"], ["a.txt, b.txt"] * 2)
    if "_1]" in quotes[0]:
        assert where(docs, quotes[1].strip()) == "b.txt"


def test_the_31st_comes_back_after_february():
    from ghostcursor.workspace.cases import later

    feb = later(dt.date(2027, 1, 31), 1, 31)
    assert (feb, later(feb, 1, 31)) == (dt.date(2027, 2, 28), dt.date(2027, 3, 31))


def test_a_paper_taken_out_and_put_back_is_checked_again():
    from ghostcursor.workspace.cases import forget, stale

    case = {"rev": "r1", "rounds": [{"rev": "r1", "findings": [{"verdict": "met", "quote": "q", "why": "w", "doc": "a.pdf"}]}]}
    assert not stale(case)
    forget(case["rounds"], "a.pdf")
    assert stale(case)


# --- company brain ----------------------------------------------------------------


@pytest.mark.parametrize("word", ["won't", "won\u2019t", "doesn't", "without"])
def test_every_not_counts(word):
    from ghostcursor.workspace.knowledge import _NEG

    assert _NEG.search(f"It {word} ship") and not _NEG.search("It will ship now")


# --- files and connectors -----------------------------------------------------------


def test_calendar_lines_outlook_writes():
    from ghostcursor.workspace.connectors import parse_ics

    text = "\n".join([
        "BEGIN:VCALENDAR", "BEGIN:VEVENT",
        'DTSTART;TZID="(UTC+01:00) Berlin";VALUE=DATE-TIME:20270331T140000',
        "SUMMARY:Review", "BEGIN:VALARM", "SUMMARY:Reminder", "END:VALARM", "END:VEVENT", "END:VCALENDAR",
    ])  # fmt: skip
    (event,) = parse_ics(text)
    assert (event["title"], event["all_day"], event["start"].hour) == ("Review", False, 14)


def test_a_phone_photo_stays_upright(tmp_path):
    from PIL import Image

    from ghostcursor.workspace.convert import convert_image, image_to_pdf

    exif = Image.Exif()
    exif[0x0112] = 6  # turn it a quarter
    Image.new("RGB", (40, 20)).save(tmp_path / "p.jpg", exif=exif)
    with Image.open(convert_image(tmp_path / "p.jpg", "png")) as out:
        assert out.size == (20, 40)
    assert image_to_pdf(tmp_path / "p.jpg").exists()


def test_no_empty_subtitle_file(tmp_path):
    from ghostcursor.workspace.convert import convert_subtitle

    (tmp_path / "a.vtt").write_text("not subtitles", encoding="utf-8")
    with pytest.raises(ValueError, match="no subtitles"):
        convert_subtitle(tmp_path / "a.vtt", "srt")


def test_a_long_pdf_says_what_was_not_read():
    from ghostcursor.workspace.documents import _unread_pages

    assert "5 more" in _unread_pages(205, False) and not _unread_pages(200, False)


def test_a_damaged_store_is_kept_before_it_is_replaced(tmp_path):
    from ghostcursor.workspace import todos, write_atomic

    (tmp_path / "todos.json").write_text('[{"id": 1, "text": "ren', encoding="utf-8")
    todos.add(tmp_path, "new")
    assert "ren" in (tmp_path / "todos.json.damaged").read_text(encoding="utf-8")
    write_atomic(tmp_path / "ok.json", "{}")
    write_atomic(tmp_path / "ok.json", "[]")
    assert not (tmp_path / "ok.json.damaged").exists()


def test_two_skill_names_stay_two():
    from ghostcursor.workspace.task_skills import _slug

    assert _slug("Müller") == "muller" and _slug("Möller") == "moller"


@pytest.mark.parametrize(
    "url, kind",
    [("https://gov.example.com/x", "unknown"), ("https://a.gov.evil.com", "unknown"),
     ("https://www.service.gov.uk", "government"), ("https://ox.ac.uk", "academic"), ("https://x.ac.evil.com", "unknown")],
)  # fmt: skip
def test_only_a_real_ending_makes_an_office(url, kind):
    from ghostcursor.workspace.contracts import categorize

    assert categorize(url).value == kind


def test_a_hostile_page_is_cleaned_quickly():
    import time

    from ghostcursor.workspace.research import _clean, _terms

    start = time.perf_counter()
    _clean("<script>" * 60_000)
    _clean("<" * 400_000)
    assert time.perf_counter() - start < 2
    assert _terms("违约金是多少") & _terms("合同的违约金")


# --- providers and tools -------------------------------------------------------------


def test_a_key_with_an_invisible_character_tries_the_next_account():
    import httpx

    from ghostcursor.providers import clients

    def ok(_request):
        return httpx.Response(200, json={})

    with pytest.raises(ProviderError) as failed:
        clients.system_one_call(
            clients.SYSTEM_ONE, "sk\u200b-x", {}, {}, transport=httpx.MockTransport(ok), deadline_s=2, cancelled=lambda: False
        )
    assert failed.value.kind.value == "auth_failed"


@pytest.mark.parametrize("error, killed", [(TimeoutError, True), (ConnectionError, True), (RuntimeError, False)])
def test_a_hung_tool_server_is_ended(monkeypatch, error, killed):
    from ghostcursor.workspace import mcp_client

    calls = []

    class Server:
        def __init__(self, *_a, **_k): pass
        def start(self): pass
        def _kill(self): calls.append("kill")
        def close(self): calls.append("close")

    def job(_server):
        raise error("x")

    monkeypatch.setattr(mcp_client, "_Server", Server)
    monkeypatch.setattr(mcp_client, "why_not", lambda: "")
    monkeypatch.setattr(mcp_client, "servers", lambda: [{"name": "s", "command": ["x"]}])
    with pytest.raises(error):
        mcp_client._with_server("s", job)
    assert calls == (["kill", "close"] if killed else ["close"])


# --- teach and pictures ----------------------------------------------------------------


def test_closing_the_window_can_be_the_last_step():
    from ghostcursor.harness.teach import ModelTeachSession, Phase
    from ghostcursor.providers import ExpectedChange, PlanStep, TeachPlan

    def session(instruction, act=None):
        plan = TeachPlan((PlanStep("Save", ExpectedChange.CHOSEN_STATE_CHANGES), PlanStep(instruction, ExpectedChange.CHOSEN_STATE_CHANGES)))
        s = ModelTeachSession("g", None, plan=plan, act=act)
        s.step, s.phase = 1, Phase.SHOWING
        return s

    s = session("Close the window")
    assert s.closed_itself() and s.phase is Phase.DONE and s.completed[-1] == (2, "the window closed")
    assert not session("Click Save").closed_itself()
    acting = session("Click OK", act=lambda *a: "")
    assert not acting.closed_itself()  # nothing was done yet: the window is lost
    acting._acted_at = 1.0
    assert acting.closed_itself()
    first = session("Close the window")
    first.plan = TeachPlan(first.plan.steps[::-1])  # closing comes first, more follows
    first.step = 0
    assert not first.closed_itself()


def test_a_control_that_moved_after_the_look_stays_grey():
    from ghostcursor.harness import vision
    from tests.test_jev_vision import MINE, RED, _frame, _red
    from tests.test_harness_teach import _c

    frame = _frame([_c(1, "Bold", "Button", (10, 50, 60, 90))])
    same = _frame([_c(1, "Bold", "Button", (10, 50, 60, 90))])
    moved = _frame([_c(1, "Bold", "Button", (10, 80, 60, 120))])
    still = lambda f: {(c.window, c.runtime_id, c.rect, c.name) for c in f.candidates}  # noqa: E731
    pixel = lambda s: vision.redact(frame, "w1", _red((400, 300)), MINE, s).getpixel((45, 80))  # noqa: E731
    assert pixel(None) == pixel(still(same)) == RED and pixel(still(moved)) == vision.GREY
    shots = lambda later: vision.pictures(frame, grab=lambda rect: _red((400, 300)), owner=MINE, later=later)  # noqa: E731
    assert shots(lambda moment: same)
    assert shots(lambda moment: None) == {}  # not checked: nothing is sent


# --- the page ---------------------------------------------------------------------------


def test_a_refused_correction_is_said(tmp_path):
    from ghostcursor.workspace.app import App

    def make():  # on the app's own thread: sqlite belongs to it
        return Workspace("work", FakeGateway(), Brain(tmp_path / "b.sqlite"), root=tmp_path / "briefs")

    app = App("work", make_workspace=make)
    try:
        with pytest.raises(ValueError, match="Not changed"):
            app.handle("brain", {"verb": "correct", "id": 999, "text": "x"})
    finally:
        app.close()


def test_replayed_cases_are_hidden_again():
    from ghostcursor.devtools.jev_replay import _scrubbed

    assert "@" not in json.dumps(_scrubbed({"a": ["mail ann@one.example"], "n": 1}))


# --- the review of this change ------------------------------------------------------------


@pytest.mark.parametrize("name", ["De\u00adlete", "Rem\u200bove", "Lo\u0308schen", "person_remove", "log_out", "Soumettre"])
def test_a_risky_name_is_seen_however_it_is_written(name):
    from ghostcursor.harness.teach import HIGH_RISK

    assert HIGH_RISK.search(name)


def test_what_follows_a_card_or_an_address_is_hidden_too():
    assert "123" not in redact.scrub("4111 1111 1111 1111 123")[0]
    assert "hunter2" not in Tainted.of("t", "bob@x.com:hunter2").text
    assert Tainted.of("t", "git at bob@x.com:8080 ok").text.endswith(":8080 ok")


def test_a_message_after_the_goal_goes_with_it(ws):
    ws._say("user", "Add page numbers in Word")
    ws.work_on("Add page numbers in Word")
    ws._say("user", "yes")
    assert "latest_request" not in ws._wanted()
    ws._say("user", "Now make a chart in Excel")
    assert ws._wanted()["latest_request"] == "Now make a chart in Excel"


def test_a_crews_own_words_never_become_the_goal(ws, monkeypatch):
    monkeypatch.setattr(ws, "discuss", lambda text: ws.work_on(text) or "ok")
    ws.work_on("Add page numbers in Word")
    assert ws._run_intent("chat", "model words", fallback="model words") == "ok"
    assert ws.goal == "Add page numbers in Word"


# --- what was still open -------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    "Izbriši|Obriši|Pošalji|Plati|Ištrinti|Siųsti|Dzēst|Sūtīt|Kustuta|Saada|Padam|Hantar|Burahin|Futa|Tuma|"
    "Suprimeix|Skrap|Eyða|Fshij|Göndər|Ezabatu".split("|"),
)
def test_more_latin_script_languages_are_asked_about(name):
    from ghostcursor.harness.teach import HIGH_RISK

    assert HIGH_RISK.search(name)


def test_stop_frees_the_person_while_a_model_is_still_answering():
    import threading
    import time

    import httpx

    from ghostcursor.providers import clients
    from ghostcursor.providers.errors import FailureKind, ProviderError

    answer, stop = threading.Event(), threading.Event()
    threading.Timer(0.2, stop.set).start()
    began = time.monotonic()
    with pytest.raises(ProviderError) as caught:
        clients._stoppable(lambda: answer.wait(20), stop.is_set)
    answer.set()
    assert caught.value.kind is FailureKind.CANCELLED and time.monotonic() - began < 5
    answer.clear()
    slow = httpx.MockTransport(lambda request: answer.wait(20) and httpx.Response(500))
    config = clients.ProviderConfig("p", "https://p.invalid", "m", None, 30)
    for call in ("_post", "responses_json_call"):  # both ways a model is asked
        stop.clear()
        threading.Timer(0.2, stop.set).start()
        began = time.monotonic()
        kw = dict(transport=slow, deadline_s=30, cancelled=stop.is_set)
        with pytest.raises(ProviderError) as caught:
            if call == "_post":
                clients._post(config, "k", "/x", {}, **kw)
            else:
                clients.responses_json_call(config, "k", [], {}, **kw)
        assert caught.value.kind is FailureKind.CANCELLED and time.monotonic() - began < 5
    answer.set()
    with pytest.raises(httpx.ConnectError):  # its own failure still arrives
        clients._stoppable(lambda: (_ for _ in ()).throw(httpx.ConnectError("x")), lambda: False)


def test_a_chat_that_carried_on_is_found_once(tmp_path):
    from ghostcursor import brief

    text = "# work\n\n## user \u00b7 2026-12-25T01:00:00+00:00\n\nthe blue invoice\n"
    for name in ("work", "work-part-1"):
        (tmp_path / f"{name}.md").write_text(text.replace("# work", f"# {name}"), encoding="utf-8")
    assert len(brief.search_briefs(tmp_path, "blue invoice")) == 1


def test_the_overlay_follows_a_screen_change_and_the_real_scale(monkeypatch):
    import win32con

    from ghostcursor.overlay import dpi, window

    moved = []
    monkeypatch.setattr(window.dpi, "virtual_screen_rect", lambda: (-1920, 0, 3840, 1080))
    monkeypatch.setattr(window.win32gui, "SetWindowPos", lambda *a: moved.append(a[2:6]))
    monkeypatch.setattr(window.win32gui, "InvalidateRect", lambda *a: None)
    monkeypatch.setattr(window, "_origin", (0, 0))
    monkeypatch.setattr(window, "_hint", (5, 5, 24, None))
    window._wnd_proc(1, win32con.WM_DISPLAYCHANGE, 0, 0)
    assert moved == [(-1920, 0, 3840, 1080)] and window._origin == (-1920, 0)
    assert window._hint is None  # it was kept from the old corner
    assert dpi.scale_factor() == dpi.ctypes.windll.user32.GetDpiForSystem() / 96


def test_the_plan_prompt_names_every_allowed_change():
    from ghostcursor.providers import ExpectedChange
    from ghostcursor.providers.gateway import PLAN_SYSTEM_PROMPT

    assert all(change.value in PLAN_SYSTEM_PROMPT for change in ExpectedChange)
    from ghostcursor.harness.act import chord_events

    assert "There is no drag" in PLAN_SYSTEM_PROMPT and chord_events("ctrl+shift+down")


def test_the_local_model_is_held_to_the_answer_format():
    import httpx

    from ghostcursor.providers import clients
    from ghostcursor.providers.schemas import TEACH_PLAN_SCHEMA

    sent = []

    def answer(request):
        sent.append(json.loads(request.content)["response_format"])
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    for name in ("ollama", "nvidia"):
        clients.chat_json_call(
            clients.SYSTEM_TWO[name], None, [], TEACH_PLAN_SCHEMA,
            transport=httpx.MockTransport(answer), deadline_s=5, cancelled=lambda: False,
        )  # fmt: skip
    local = json.dumps(sent[0]["json_schema"]["schema"])
    assert "expected_change" in local and "maxLength" not in local  # Ollama refuses it
    assert sent[1] == {"type": "json_object"} and "maxLength" in json.dumps(TEACH_PLAN_SCHEMA)
