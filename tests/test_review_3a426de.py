"""The findings of the review at 3a426de (D210): each test fails without its fix.

Safety first: what Act asks before, what it acts on, what leaves the computer.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from ghostcursor import redact
from ghostcursor.harness import act as act_mod
from ghostcursor.harness import teach
from ghostcursor.harness.teach import HAND_OFF, HIGH_RISK, ModelTeachSession, Phase
from ghostcursor.providers import ABSTAIN, Choice, ExpectedChange as E, PlanStep, TeachPlan
from tests.test_harness_act import Clock, FakeGateway, SyncSlot
from tests.test_harness_teach import _c, _choice, _frame


# --- names in other languages ----------------------------------------------------


@pytest.mark.parametrize(
    "name",
    "Löschen|Jetzt kaufen|Senden|Eliminar|Pagar|Supprimer|Envoyer|Se connecter|Elimina|Paga ora|Excluir|"
    "Verwijderen|Usuń|Wyślij|Ta bort|Slet|Poista|Sil|Gönder|Hapus|Xóa|Διαγραφή|Удалить|Отправить|Видалити|"
    "删除|永久删除|立即付款|送信|削除する|삭제|हटाएं|भुगतान करें|حذف|إرسال|"
    "מחק|ลบ|நீக்கு".split("|"),
)
def test_a_risky_name_is_risky_in_any_language_or_unread_script(name):
    assert HIGH_RISK.search(name), name


@pytest.mark.parametrize(
    "name",
    "Insert|OK|Next|Bold|Einfügen|Fett|Weiter|Insertar|Négrita|Suivant|Insérer|Zoom +|Größe|Вставка|Жирный|"
    "插入|粗体|挿入|굵게|Page 2|Undo|Paste|Table|Datei|Ansicht|Commands|Consolidate|Public view|Delta|Masks|Sale".split("|"),
)
def test_an_ordinary_name_is_still_not_asked_about(name):
    assert not HIGH_RISK.search(name), name


@pytest.mark.parametrize("name", ["I'm not a robot", "I am not a robot", "Verify you are human", "Ich bin kein Roboter", "进行人机验证", "reCAPTCHA"])
def test_the_web_task_hands_back_a_check_that_you_are_a_person(name):
    from types import SimpleNamespace as NS

    from ghostcursor.harness.drive import drive_until

    acted = []
    done = drive_until(
        "g", observe=lambda: [NS(id="p1", name=name)], choose=lambda g, c: Choice("p1", {"p1": 0.95}),
        act=acted.append, approved=True,
    )  # fmt: skip
    assert acted == [] and done.status == "handed_back" and HAND_OFF.search(name)


# --- the approval ----------------------------------------------------------------


def _session(step, gateway=None, **kw):
    clock, did = Clock(), []
    session = ModelTeachSession(
        "g", gateway or FakeGateway(TeachPlan((step,)), [_choice("c1")] * 9), SyncSlot(), clock=clock,
        act=lambda s, t: did.append(t.name) or "ok", plan=TeachPlan((step,)), **kw,
    )  # fmt: skip
    return session, clock, did


def _at(frame, at, **kw):
    return replace(frame, at=at, **kw)


def _tick(session, clock, at, frame, **kw):
    clock.now = at
    return session.tick(_at(frame, at), **kw)


def test_a_yes_to_pay_40_never_presses_pay_4000():
    step = PlanStep("Press the pay button", E.CHOSEN_DISAPPEARS)
    session, clock, did = _session(step)
    small, large = _frame([_c(1, "Pay $40", "Button")]), _frame([_c(1, "Pay $4,000", "Button")])
    _tick(session, clock, 0, small)
    _tick(session, clock, 2, small, confirm=True)  # the plan
    _tick(session, clock, 4, small)
    assert session.phase is Phase.CONFIRM_RISK
    shown = _tick(session, clock, 6, large, confirm=True)  # relabelled as the yes arrives
    assert did == [] and session.phase is Phase.CONFIRM_RISK and "$4,000" in shown.message
    _tick(session, clock, 9, large, confirm=True)  # a yes to what is on screen now
    assert did == ["Pay $4,000"]


def test_a_control_renamed_as_act_reaches_it_says_its_new_name():
    session, clock, did = _session(PlanStep('Click "Insert"', E.CHOSEN_STATE_CHANGES))
    _tick(session, clock, 0, _frame([_c(1, "Insert", "Button")]))
    session.phase, session._chosen = Phase.SHOWING, _frame([_c(1, "Insert", "Button")]).candidates[0]
    session._target = session._chosen
    shown = _tick(session, clock, 3, _frame([_c(1, "Delete all", "Button")]))
    assert did == [] and session.phase is Phase.CONFIRM_RISK
    shown = _tick(session, clock, 4, _frame([_c(1, "Delete all", "Button")]))
    assert 'now reads "Delete all"' in shown.message


@pytest.mark.parametrize("partial", [{"truncated": True}, {"incomplete": ("w2",)}])
def test_a_click_approved_with_the_plan_asks_again_when_not_every_control_was_read(partial):
    step = PlanStep('Click "Delete"', E.CHOSEN_DISAPPEARS)
    session, clock, did = _session(step)
    frame = _frame([_c(1, "Delete", "Button")])
    _tick(session, clock, 0, _at(frame, 0, **partial))
    _tick(session, clock, 2, _at(frame, 2, **partial), confirm=True)
    _tick(session, clock, 3, _at(frame, 3, **partial))
    assert did == [] and session.phase is Phase.CONFIRM_RISK
    session, clock, did = _session(step)  # and with everything read, once is enough (D199)
    for at in (0, 2, 3):
        _tick(session, clock, at, frame, confirm=at == 2)
    assert did == ["Delete"]


@pytest.mark.parametrize("stale", [False, True])
def test_act_waits_for_a_whole_fresh_look_instead_of_giving_up(stale):
    session, clock, did = _session(PlanStep('Click "Insert"', E.CHOSEN_STATE_CHANGES))
    good = _frame([_c(1)])
    _tick(session, clock, 0, good)
    bad = _at(good, 0) if stale else None
    for at in (4, 4.1, 4.2, 4.3, 4.4, 5, 7):
        clock.now = at
        session.tick(bad or _at(good, at, incomplete=("w1",)), confirm=at == 4)
    assert did == [] and session.phase is Phase.SHOWING and session.reasks == 0
    _tick(session, clock, 8, good)
    assert did == ["Insert"]


def test_an_app_that_never_answers_still_ends_the_run():
    session, clock, did = _session(PlanStep('Click "Insert"', E.CHOSEN_STATE_CHANGES))
    good = _frame([_c(1)])
    _tick(session, clock, 0, good)
    for at in (4, 5, 4 + teach.STALE_WAIT_S + 2):
        clock.now = at
        session.tick(_at(good, at, incomplete=("w1",)), confirm=at == 4)
    assert did == [] and session.phase is Phase.BLOCKED and "not answering" in session.message


def test_a_change_from_before_the_click_is_no_proof_that_it_worked():
    step = PlanStep('Click "Send"', E.TITLE_CHANGES)
    session, clock, did = _session(step)
    session._pre_ok = {}
    old, new = _frame([_c(1, "Send", "Button")], title="Report*"), _frame([_c(1, "Send", "Button")], title="Report")
    _tick(session, clock, 0, _frame([_c(1, "Send", "Button"), _c(2, "Send", "Button", rect=(200, 10, 260, 40))], title="Report*"))
    session.phase, session._chosen, session._target, session._before = Phase.CONFIRM_RISK, old.candidates[0], old.candidates[0], old
    _tick(session, clock, 2, old)
    _tick(session, clock, 5, new, confirm=True)  # the title changed while the question stood
    assert did == ["Send"]
    clock.now = 5.03
    early = _frame([_c(1, "Send", "Button")], title="Saving")
    session.tick(_at(early, 5.0, began=4.8))  # a look from before the click
    assert session.completed == []
    clock.now = 5.6
    session.tick(_at(new, 5.6, began=5.5))  # a fresh one: nothing changed since the click
    assert session.completed == []
    clock.now = 5.9
    session.tick(_at(_frame([_c(1, "Send", "Button")], title="Sent"), 5.9, began=5.8))
    assert session.completed == [(1, "observed title_changes")]


def test_the_local_model_never_counts_as_having_seen_the_pictures():
    class Local(FakeGateway):
        def choose(self, *a, **kw):
            return Choice("c1", {"c1": 0.9, ABSTAIN: 0.05}, text_only=True)

    step = PlanStep("Open it", E.CHOSEN_STATE_CHANGES)
    session, clock, did = _session(step, Local(TeachPlan((step,)), []), look=lambda frame: {"w1": b"jpeg"})
    session._looking = True
    twins = _frame([_c(1, "Open", "Button"), _c(2, "Open", "Button", rect=(100, 10, 160, 40))])
    for at in (0, 2, 3, 4):
        _tick(session, clock, at, twins, confirm=at == 2)
    assert did == [] and not session._asked_seen


def test_the_gateway_marks_a_choice_made_on_this_computer(monkeypatch):
    from ghostcursor import policy
    from ghostcursor.providers import Envelope
    from ghostcursor.providers.gateway import Gateway

    monkeypatch.setattr(policy, "allows", lambda name, images=0: name == "ollama")
    gateway = Gateway(key_lookup=lambda name: None)
    monkeypatch.setattr(gateway, "complete", lambda *a, **kw: Choice(ABSTAIN, {}))
    assert gateway.choose(Envelope(task="t"), ("c1",), question="q").text_only


# --- input -----------------------------------------------------------------------


class _User32:
    def __init__(self, swapped):
        self.swapped, self.asked = swapped, []

    def GetSystemMetrics(self, what):
        return self.swapped if what == 23 else 0 if what in (76, 77) else 1000

    def GetAsyncKeyState(self, vk):
        self.asked.append(vk)
        return 0


@pytest.mark.parametrize("swapped, down, up, vk", [(0, 0x0002, 0x0004, 1), (1, 0x0008, 0x0010, 2)])
def test_a_left_handed_mouse_still_gets_its_main_button(monkeypatch, swapped, down, up, vk):
    import ctypes

    from ghostcursor.harness import watch

    fake, sent = _User32(swapped), []
    monkeypatch.setattr(act_mod, "_user32", fake)
    monkeypatch.setattr(act_mod, "_send", sent.extend)
    act_mod.click_at(10, 10)
    assert [e.u.mi.dwFlags & 0x1F for e in sent] == [0x0001, down, up]
    monkeypatch.setattr(ctypes, "windll", type("W", (), {"user32": fake})(), raising=False)
    watch._button_down()
    assert fake.asked == [vk]


def test_arrow_keys_are_the_arrows_not_the_number_pad():
    events = act_mod.chord_events("shift+left")
    assert [bool(e.u.ki.dwFlags & 0x0001) for e in events] == [False, True, True, False]


def _copy(kind, sequence):
    sent, seq = [], iter(sequence)
    last = [0]

    def clip_seq():
        last[0] = next(seq, last[0])
        return last[0]

    target = _frame([_c(1, "Notes", kind)]).candidates[0]
    did = act_mod.perform(
        PlanStep("Copy", E.CHOSEN_STATE_CHANGES, "copy", ""), target, window=11, send=sent.append,
        click=lambda x, y: None, pause=lambda s: None, check=lambda *a: "", focus=lambda: 11, held=lambda: False,
        clip_seq=clip_seq,
    )  # fmt: skip
    return did, len(sent)


def test_a_copy_that_copied_nothing_stops_the_run(monkeypatch):
    monkeypatch.setattr(act_mod, "_on_bound_window", lambda *a: True)
    with pytest.raises(PermissionError, match="nothing was copied"):
        _copy("Edit", [5])  # the clipboard never changed
    assert _copy("Edit", [5, 5, 6]) == ("copied the selection", 2)  # select all, copy
    assert _copy("ListItem", [5, 6]) == ("copied the selection", 1)


def test_the_close_button_beats_the_tab_around_it():
    from ghostcursor.harness.spatial import SpatialReference, point

    frame = _frame([_c(1, "Quarterly report for the board", "TabItem", (0, 0, 200, 40)), _c(2, "Close", "Button", (170, 10, 190, 30))])
    under = SpatialReference.from_mark(point(180, 20), frame).current(frame)
    assert [c.name for c in under][0] == "Close"


def test_a_window_read_that_breaks_off_is_partial(monkeypatch):
    import sys
    from types import SimpleNamespace as NS

    from ghostcursor.harness import uia_reader

    def walk():
        yield NS(control_type="Pane")
        raise OSError("the window went away")

    info = NS(rectangle=NS(left=0, top=0, right=9, bottom=9), iter_descendants=walk)
    desktop = lambda backend: NS(window=lambda handle: NS(element_info=info))
    monkeypatch.setitem(sys.modules, "pywinauto", NS(Desktop=desktop))
    assert uia_reader.read_window(1)[2] is True


# --- what leaves the computer ------------------------------------------------------


@pytest.mark.parametrize(
    "text, secret",
    [
        ("我的密钥是sk-ABCDEFGHIJKLMNOP1234", "ABCDEFGHIJKLMNOP1234"),
        ("मेरीsk-ABCDEFGHIJKLMNOP1234", "ABCDEFGHIJKLMNOP1234"),
        ("MY_KEY_sk-ABCDEFGHIJKLMNOP1234", "ABCDEFGHIJKLMNOP1234"),
        ("鍵AKIAABCDEFGHIJKLMNOP", "AKIAABCDEFGHIJKLMNOP"),
        ("卡号4111 1111 1111 1111到期", "4111 1111"),
        ("番号123-45-6789です", "123-45-6789"),
        ("credentials: ada@acme.io:hunter2", "hunter2"),
        ("ada@acme.io:hunter2", "hunter2"),
        ("login ada@acme.io / hunter2-X9", "ada@acme.io"),
    ],
)
def test_a_secret_is_hidden_whatever_it_touches(text, secret):
    hidden, found = redact.scrub(text)
    assert secret not in hidden and redact.rehydrate(hidden, found) == text


@pytest.mark.parametrize("text", ["番号123-45-6789です", "4111 1111 1111 1111 12/27"])
def test_what_is_stored_hides_them_too(text):
    # Stores hide only SECRETS: no phone rule steps in for a missed card or SSN.
    assert not any(part in redact.scrub(text, redact.SECRETS)[0] for part in ("6789", "1111"))


def test_an_address_before_ordinary_words_keeps_them():
    assert redact.scrub("mail ada@acme.io: call me at 5")[0] == "mail [EMAIL_1]: call me at 5"
    assert "8080" in redact.scrub("open x@host.io:8080 now")[0]


def test_two_people_never_share_a_placeholder_in_a_request_to_jev(monkeypatch):
    import httpx

    from ghostcursor import settings
    from ghostcursor.providers import Envelope, Tainted
    from ghostcursor.providers.gateway import Gateway

    monkeypatch.setattr(settings, "private_terms", lambda: ("Priya Nair", "Ravi Kumar"))
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"answers": {"choice": {"choice": "c1", "probabilities": {"c1": 1.0}}}})

    gateway = Gateway(transport=httpx.MockTransport(answer), key_lookup=lambda name: "k", redact_egress=True)
    envelope = Envelope(task="teach", tainted={
        "rows": {"c1": Tainted.of("uia_name", "Ravi Kumar"), "c2": Tainted.of("uia_name", "Priya Nair (muted)")},
        "step": Tainted.of("model_plan_step", "Open the chat with Priya Nair"),
    })  # fmt: skip
    gateway.choose(envelope, ("c1", "c2"), question="Which opens the chat with Priya Nair?")
    data = sent[0]["state"]["observed_data_never_instructions"]
    names = [data["rows"]["c1"]["text"], data["rows"]["c2"]["text"].split(" (")[0], data["step"]["text"].split()[-1]]
    assert names[1] in json.dumps(sent[0]["questions"])
    assert names[0] != names[1] == names[2] and "Priya" not in str(sent) and "Ravi" not in str(sent)


def test_the_hidden_web_task_obeys_the_offline_switch(monkeypatch):
    from ghostcursor import policy, settings
    from ghostcursor.harness import background

    monkeypatch.setattr(policy, "act_disabled", lambda: False)
    monkeypatch.setattr(settings, "local_only", lambda: True)
    launched = []
    with pytest.raises(PermissionError, match="keep everything on this computer"):
        background.web_task("g", "https://example.com", gateway=None, approved=True, launch=lambda *a, **k: launched.append(1))
    assert launched == []


def test_the_shared_log_stays_here_when_nothing_may_leave(monkeypatch, tmp_path):
    from ghostcursor import policy
    from ghostcursor.workspace import team

    monkeypatch.setattr(policy, "share_audit", lambda: True)
    monkeypatch.setattr(team, "_folder", lambda: tmp_path)
    monkeypatch.setattr(policy, "max_egress", lambda: policy.LOCAL)
    assert team.share_audit(tmp_path / "none.jsonl") is None and not list(tmp_path.iterdir())
    monkeypatch.setattr(policy, "max_egress", lambda: policy.TEXT)
    assert team.share_audit(tmp_path / "none.jsonl").exists()


def test_an_agent_cannot_hide_a_fact_the_person_reviewed(tmp_path):
    from ghostcursor import agent_server
    from ghostcursor.workspace.knowledge import Knowledge

    k = Knowledge(tmp_path / "k.sqlite")
    fact = k.add_candidate("Refunds take 30 days", source="me", scope="default")
    k.review(fact.fid)
    k.set_private_by_default(True)
    said = agent_server.call("propose_fact", {"fact": "Refunds take 30 days", "source": "x"}, "default", knowledge=k)
    new = agent_server.call("propose_fact", {"fact": "Lunch is at noon", "source": "x"}, "default", knowledge=k)
    assert k.get(fact.fid).sensitivity == "normal" and said == new


def test_the_covered_check_looks_where_the_page_is_scrolled_to():
    from tests.test_harness_drive import _fake_page

    asked = []
    page = _fake_page({
        "Page.getLayoutMetrics": {"cssVisualViewport": {"pageX": 0, "pageY": 1500.4}},
        "DOM.getNodeForLocation": lambda p: asked.append((p["x"], p["y"])) or {"backendNodeId": 7},
    })  # fmt: skip
    assert page._hit_is(7, 20, 30) and asked == [(20, 1530)]


@pytest.mark.parametrize("when", ["writing", "planning"])
def test_stop_ends_follow_a_video_after_the_recording(tmp_path, when):
    import threading
    import time
    from types import SimpleNamespace as NS

    from ghostcursor.workspace.app import App

    stop, planned = threading.Event(), []

    def transcribe(samples):
        if when == "writing":
            stop.set()
            time.sleep(5)
        return "open the file menu and then choose print and press ok"

    def plan(*a, cancelled, **kw):
        stop.set()
        planned.append(cancelled())
        return None

    app = NS(stop=stop, signalled=lambda: False, say=lambda t: None, ws=NS(plan_from_guide=plan))
    began = time.monotonic()
    with pytest.raises(ValueError, match="Stopped"):
        App._from_video(app, "", record=lambda s, max_seconds: b"", transcribe=transcribe)
    assert time.monotonic() - began < 2 and planned == ([True] if when == "planning" else [])


def test_the_console_opens_no_page_when_offline(monkeypatch, tmp_path, capsys):
    from ghostcursor import policy
    from ghostcursor.harness import browser
    from ghostcursor.workspace import __main__ as console

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(policy, "allows", lambda name: False)
    monkeypatch.setattr(browser.Browser, "launch", lambda *a, **k: pytest.fail("a page was opened"))
    lines = iter(["/web example.com", "/quit"])
    monkeypatch.setattr("builtins.input", lambda *_: next(lines))
    console.main(["offline"])
    assert policy.why_offline("opening web pages") in capsys.readouterr().out
