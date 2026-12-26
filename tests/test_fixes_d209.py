"""D209: the open small issues, closed."""

from __future__ import annotations

import sys
import threading
import time

import pytest

from ghostcursor import redact
from ghostcursor.harness import teach, watch as watch_mod
from ghostcursor.harness.teach import HAND_OFF, HIGH_RISK, Phase
from ghostcursor.providers import ExpectedChange as E
from ghostcursor.providers import PlanStep, TeachPlan
from ghostcursor.workspace import documents, mcp_client, sharing
from ghostcursor.workspace.brain import Brain
from ghostcursor.workspace.knowledge import Knowledge
from tests.test_harness_act import _c, _choice, _frame, _nothing_held, _session  # noqa: F401
from tests.test_watch_me import Observer


@pytest.mark.parametrize("name", ["Turn camera on", "Turn your microphone on", "Present", "▶ Present", "Turn notifications off", "Turn off", "Switch camera on", "Switch notifications off", "Present in Teams", "Start presenting"])
def test_these_ask_first(name):
    assert HIGH_RISK.search(name)


@pytest.mark.parametrize("name", ["Presentation", "Select the present day", "Go to the present month", "Turn the page"])
def test_these_do_not(name):
    assert not HIGH_RISK.search(name)


@pytest.mark.parametrize("name", ["Turn firewall off", "Turn Windows Defender Firewall off", "Switch real-time protection off", "Turn off Defender"])
def test_switching_protection_off_is_the_persons(name):
    assert HAND_OFF.search(name)


def _approval(*steps):
    session, _, _ = _session([PlanStep(t, E.CHOSEN_STATE_CHANGES, a, x) for t, a, x in steps], [], plan_given=True)
    shown = session.tick(_frame([_c(1)]))
    assert shown.phase is Phase.APPROVE
    return shown.message


def test_a_paste_with_nothing_copied_before_it_is_said():
    paste, warning = ("Paste it", "paste", ""), "look at your clipboard first"
    assert warning in _approval(paste)
    assert warning in _approval(("Click A", "click", ""), paste)
    assert warning in _approval(paste, ("Copy", "copy", ""))
    assert warning not in _approval(("Copy", "copy", ""), paste)
    assert warning not in _approval(("Copy", "keys", "Ctrl+C"), paste)
    assert warning not in _approval(("Type", "type", "x"))


def _click(frame, over, just_opened):
    polls, said = [0], []
    plan = watch_mod.watch(
        Observer(frame), 1e9, done=lambda: polls[0] > 3, stop=lambda: False, say=said.append,
        button=lambda: polls[0] == 1, cursor=lambda: (20, 20), windows_at=lambda x, y: over,
        just_opened=just_opened, clock=lambda: 0.0, sleep=lambda _: polls.__setitem__(0, polls[0] + 1),
    )  # fmt: skip
    return plan, " ".join(said)


def test_a_click_in_a_window_that_just_opened_is_not_guessed():
    frame = _frame([_c(1, "Insert", "TabItem", rect=(10, 10, 60, 30))])
    main = {b.hwnd for b in frame.windows}
    plan, said = _click(frame, main | {999}, lambda f, label: True)
    assert plan is None and "only just opened" in said
    assert _click(frame, main | {999}, lambda f, label: False)[0]  # a dialog already read
    assert _click(frame, main, lambda f, label: pytest.fail("asked for the window itself"))[0]


def test_just_opened_compares_with_the_last_look(monkeypatch):
    import dataclasses

    from ghostcursor.harness import uia_reader

    frame = _frame([_c(1)])
    label = frame.windows[0].label
    frame = dataclasses.replace(frame, facts=((label, "t", 1),))
    for now, opened in ((1, False), (2, True)):
        monkeypatch.setattr(uia_reader, "window_facts", lambda *a, now=now: ("t", now))
        assert watch_mod._just_opened(frame, label) is opened


def test_part_of_an_unspaced_sentence_is_found(tmp_path):
    assert not redact.pairs("report 12")
    brain = Brain(tmp_path / "b.sqlite")
    for note, part in (("请每周五发送销售报告", "销售报告"), ("ส่งรายงานทุกวันศุกร์", "รายงาน")):
        brain.remember("fact", note, origin="user_stated", confidence=1.0, user_turn=note)
        assert [m.text for m in brain.search(part)] == [note]
    assert not brain.search("天气")
    k = Knowledge(tmp_path / "k.sqlite")
    k.approve(k.add_candidate("请每周五发送销售报告给经理", source="owner", scope="default").fid)
    assert len(k.recall("销售报告", "default")) == 1 and not k.recall("天气", "default")
    k = Knowledge(tmp_path / "k.sqlite")  # built again at open
    assert len(k.recall("销售报告", "default")) == 1


def test_finding_by_parts_never_makes_two_facts_one(tmp_path):
    k = Knowledge(tmp_path / "k.sqlite")
    said = ["使用Excel导出销售报告", "使用Word导出销售报告", "退款超过五百元需要经理批准之后才能付款给客户", "退款超过五百元不需要经理批准之后才能付款给客户"]
    assert [did for did, _ in k.ingest(said, source="x", scope="default")] == ["added"] * 4
    brain = Brain(tmp_path / "b.sqlite")
    keep = dict(origin="user_stated", confidence=1.0)
    for note in ("我每天使用Excel写报告", "我每天使用Word写报告"):
        brain.remember("fact", note, user_turn=note, **keep)
    assert len(brain.list()) == 2
    for heard, said in (("会议在9月8日举行", "会议在5月3日举行"), ("The meeting is on 9 May", "The meeting is on 5 May")):
        assert brain.remember("fact", heard, user_turn=said, **keep).scope == "session"


def test_a_page_windows_cannot_read_keeps_the_others(monkeypatch):
    monkeypatch.setattr(documents, "_upright", lambda d: d)
    monkeypatch.setattr(documents, "_model", lambda: None)

    def read(pages):
        if pages == [b"bad"]:
            raise ValueError("Windows could not read that scan")
        return ["text"]

    monkeypatch.setattr(documents, "_read_with_windows", read)
    assert documents.read_pictures([b"a", b"bad", b"c"]) == ["text"] + ["(This page could not be read.)"] * 2
    with pytest.raises(ValueError, match="could not read"):
        documents.read_pictures([b"bad"])


def test_stop_ends_the_search_for_reworded_conflicts(tmp_path):
    k = Knowledge(tmp_path / "k.sqlite")
    for text in ("The refund window is 30 days", "The refund period is 14 days"):
        k.approve(k.add_candidate(text, source="owner", scope="default").fid)
    assert k.maybe_reworded("default")
    assert k.maybe_reworded("default", cancelled=lambda: True) == []


def test_a_file_waiting_for_the_reader_says_so_and_hears_stop(monkeypatch):
    monkeypatch.setattr(documents, "_upright", lambda d: d)
    seen, stop = [], threading.Event()

    def progress(page, of):
        seen.append((page, of))
        stop.set()

    with documents._reader_lock:
        with pytest.raises(ValueError, match="Stopped"):
            documents.read_pictures([b"x", b"y"], progress=progress, cancelled=stop.is_set)
    assert seen == [(0, 2)] and documents._reader_lock.acquire(timeout=0)
    documents._reader_lock.release()


def test_the_papers_a_teammate_changed_are_named():
    def case(**docs):
        return {"docs": [{"name": n.replace("_", "."), "text": t} for n, t in docs.items()]}

    before = case(lease_pdf="a", id_pdf="b", old_pdf="c")
    after = case(lease_pdf="A2", id_pdf="b", new_pdf="d")
    assert sharing.papers_changed(before, after) == "added new.pdf; replaced lease.pdf; took away old.pdf"
    assert sharing.papers_changed(before, before) == ""


@pytest.mark.parametrize("stopped", [True, False])
def test_a_tools_child_ends_with_stop_even_when_its_parent_has_gone(tmp_path, stopped):
    beat = tmp_path / "beat.txt"
    child = tmp_path / "child.py"
    child.write_text(
        "import time\nend = time.time() + 6\n"  # so a failed test leaves nothing running
        # appends: a rewritten file is empty for a moment, and two such reads look equal
        f"while time.time() < end: open({str(beat)!r}, 'a').write('x'); time.sleep(0.05)\n",
        encoding="utf-8",
    )
    parent = tmp_path / "parent.py"
    parent.write_text(
        "import subprocess, sys, time\ntime.sleep(0.5)\n"
        f"subprocess.Popen([sys.executable, '-I', {str(child)!r}], stdin=-3, stdout=-3, stderr=-3)\n",
        encoding="utf-8",
    )
    server = mcp_client._Server([sys.executable, "-I", str(parent)])
    server.proc.wait(10)
    end = time.monotonic() + 10
    while not beat.exists() and time.monotonic() < end:
        time.sleep(0.05)
    assert beat.exists()
    server._kill() if stopped else server.close()
    time.sleep(0.4)
    last = beat.stat().st_size
    time.sleep(0.4)
    # After a good end, what it opened for the person (a browser) stays.
    assert (beat.stat().st_size == last) is stopped


def test_no_click_is_ever_made_twice():
    """Whatever the reason to look again, a step already done is not redone."""

    session, done, _ = _session([PlanStep('Click "OK"', E.CHOSEN_STATE_CHANGES)], [_choice("c1")] * 3)
    frame = _frame([_c(1, "OK", state="selected=0")])
    session.tick(frame)
    session.tick(frame, confirm=True)
    assert done == [("click", "OK")]
    session._reask("the control moved or went away")
    for _ in range(4):
        session.tick(frame)
    assert session.phase is Phase.BLOCKED and len(done) == 1
    assert teach.MAX_REASKS  # looking again before anything was done still works (test_harness_teach)
