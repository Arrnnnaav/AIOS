"""Claude Code run and watched by Orbyn (D218), with a pretend program that
speaks the lines recorded from the real one (2.1.358)."""

import itertools
import json
import queue
import threading
import time

import pytest

from ghostcursor import policy, settings
from ghostcursor.harness import act
from ghostcursor.workspace import app as appmod
from ghostcursor.workspace import claude_code, commands
from tests.test_hey_bro_and_claude import APPS, nothing_real, work  # noqa: F401 - fixtures

SID = "aaf250f3-14f2-4ded-8ee3-dd039fde07d0"


class Program:
    """The pretend claude.exe: SCRIPT(program) says lines and reads answers."""

    def __init__(self, script):
        self.script, self.args, self.how = script, None, None
        self.out, self.got, self.dead = queue.Queue(), queue.Queue(), threading.Event()
        self.stdin, self.ids = self, itertools.count()

    def __call__(self, args, **how):
        self.args, self.how = args, how
        threading.Thread(target=self._run, daemon=True).start()
        return self

    def _run(self):
        try:
            self.script(self)
        except queue.Empty:
            pass  # the test is over
        self.out.put(None)

    def write(self, raw):
        self.got.put(json.loads(raw))

    def flush(self):
        pass

    def close(self):
        self.closed = True

    def wait(self, timeout):
        assert self.closed

    @property
    def stdout(self):
        return iter(self.out.get, None)

    def poll(self):
        return 0 if self.dead.is_set() else None

    def kill(self):
        self.dead.set()
        self.out.put(None)

    def say(self, **event):
        self.out.put(json.dumps(event).encode())

    def read(self):
        return self.got.get(timeout=5)

    def start(self):
        said = self.read()["message"]["content"]
        self.say(type="system", subtype="init", session_id=SID, slash_commands=["compact", "review"])
        return said

    def does(self, tool, given, result="", bad=False, sid="t"):
        sid += str(next(self.ids))
        self.say(type="assistant", message={"content": [{"type": "tool_use", "id": sid, "name": tool, "input": given}]})
        self.say(type="user", message={"content": [{"type": "tool_result", "tool_use_id": sid, "content": result, "is_error": bad}]})

    def ask(self, tool, given, rid="r1", **more):
        self.say(type="control_request", request_id=rid, request={"subtype": "can_use_tool", "tool_name": tool, "input": given, **more})

    def end(self, text="done", **more):
        self.say(**{"type": "result", "subtype": "success", "is_error": False, "result": text, **more})


def until(true, seconds=5.0):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.005)


@pytest.fixture
def start(work, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(claude_code.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(claude_code, "STOP_S", 0.05)
    monkeypatch.setattr(claude_code, "end_tree", lambda p: p.kill())
    runs = []

    def go(*scripts, text="add a chart", verdict="done", trust=True, **kw):
        if trust:
            claude_code._remember(claude_code._trust_key(work.root / "MarketHub"), "yes")
        programs = [Program(s) for s in scripts]
        waiting = list(programs)
        judged = []

        def judge(*seen, cancelled):
            judged.append(seen)
            if isinstance(verdict, Exception):
                raise verdict
            return {"verdict": verdict, "why": "It fits.", "next": ""}

        run = claude_code.Run("MarketHub", work.root / "MarketHub", judge=kw.pop("judge", judge), spawn=lambda *a, **k: waiting.pop(0)(*a, **k), **kw)
        run.programs, run.judged = programs, judged
        runs.append(run)
        run.say(text)
        return run

    go.folder = work.root / "MarketHub"
    yield go
    for run in runs:
        run.close()


def finish(run):
    until(lambda: not run.running)
    return run.view()


# --- working ---------------------------------------------------------------


def test_it_works_reports_and_is_judged_by_what_was_seen(start):
    def script(p):
        p.said = p.start()
        p.does("Edit", {"file_path": r"C:\w\chart.py", "old_string": "a", "new_string": "b"}, "ok")
        p.does("Bash", {"command": "pytest -q"}, "5 passed in 0.1s")
        p.end("I added the chart. All tests pass.")

    seen = finish(run := start(script))
    assert (seen["state"], seen["verdict"], seen["files"], seen["tests"]) == ("done", "done", ["chart.py"], "passed")
    assert seen["report"].startswith("I added the chart") and seen["commands"] == ["compact", "review"]
    ((request, report, record),) = run.judged
    assert request == "add a chart" and "chart.py" in record and "5 passed" in record and "All tests" in report
    program = run.programs[0]
    assert program.said.startswith("My request: add a chart")
    assert "add a chart" not in " ".join(program.args)  # the words are never an option
    assert program.args[program.args.index("--permission-mode") + 1] == "manual"
    assert not {"--dangerously-skip-permissions", "bypassPermissions", "acceptEdits"} & set(program.args)
    assert program.how["cwd"].endswith("MarketHub") and not program.how.get("shell")


def test_nothing_starts_in_a_folder_until_the_person_trusts_it(start, tmp_path, work):  # noqa: F811
    def script(p):
        p.start()
        p.end()

    folder = work.root / "MarketHub"
    for press in (lambda run: run.answer(run.asking["id"], "deny"), lambda run: run.stop()):
        run = start(script, trust=False)
        until(lambda run=run: run.asking)
        assert run.asking["kind"] == "trust" and "start programs" in run.asking["detail"] and str(folder) in run.asking["detail"]
        for wrong in ("", "edits", "answer"):
            with pytest.raises(ValueError):
                run.answer(run.asking["id"], wrong)
        press(run)
        assert finish(run)["state"] == "stopped" and run.programs[0].args is None and not claude_code.trusted(folder)
    run = start(script, trust=False)
    until(lambda: run.asking)
    run.answer(run.asking["id"], "allow")
    assert finish(run)["state"] == "done" and claude_code.trusted(folder)
    run = start(script, trust=False)  # asked once
    assert finish(run)["state"] == "done"


def test_a_folder_trusted_in_claude_code_itself_is_not_asked_again(start, tmp_path, work):  # noqa: F811
    known, folder = tmp_path / "home" / ".claude.json", work.root / "MarketHub"
    known.parent.mkdir()

    def trust(path, on=True):
        known.write_text(json.dumps({"projects": {str(path).replace("\\", "/"): {"hasTrustDialogAccepted": on}}}), encoding="utf-8")

    trust(work.root)  # the folder above says nothing about this one
    assert not claude_code.trusted(folder)
    trust(folder, False)
    assert not claude_code.trusted(folder)
    trust(folder)
    assert claude_code.trusted(folder)


def test_it_goes_on_in_the_same_conversation_and_starts_anew_when_that_is_gone(start):
    def script(p):
        p.said = p.start()
        p.end()

    finish(start(script))
    run = start(script, text="now in blue")
    finish(run)
    assert run.programs[0].args[-2:] == ["--resume", SID] and run.programs[0].said == "now in blue"
    run = start(lambda p: None, script)  # the old conversation is not there any more
    assert finish(run)["state"] == "done"
    assert "--resume" not in run.programs[1].args


def test_words_said_while_it_works_wait_for_its_turn_to_end(start):
    go = threading.Event()

    def script(p):
        p.start()
        go.wait(5)
        p.end("one")
        p.second = p.read()["message"]["content"]
        p.end("two")

    run = start(script)
    assert run.say("and make it blue") is False
    go.set()
    assert finish(run)["report"] == "two"
    assert run.programs[0].second == "and make it blue" and "and make it blue" in run.judged[0][0]


def test_a_failed_sign_in_is_not_called_done(start):
    def script(p):
        p.start()
        p.end("Not logged in. Please run /login", is_error=True)

    run = start(script)
    seen = finish(run)
    assert (seen["state"], seen["verdict"]) == ("failed", "failed") and "/login" in seen["why"] and run.judged == []


# --- the person's permission ----------------------------------------------


def asks(tool, given, **more):
    def script(p):
        p.start()
        p.ask(tool, given, **more)
        p.answer = p.read().get("response")
        p.end()

    return script


def test_nothing_is_allowed_until_the_person_presses_it(start):
    called = []
    run = start(asks("Bash", {"command": "rm -rf build && npm test"}), asks=called.append)
    until(lambda: run.asking)
    time.sleep(0.05)
    ask = run.asking
    assert ask["detail"] == "rm -rf build && npm test" and ask["careful"] and called == [run]
    assert run.programs[0].got.empty() and run.running
    for wrong in ("", "yes", "answer", "edits"):  # no such offer was made
        with pytest.raises(ValueError):
            run.answer("r1", wrong)
    with pytest.raises(ValueError):
        run.answer("another", "allow")
    assert run.programs[0].got.empty()
    run.answer("r1", "allow")
    finish(run)
    assert run.programs[0].answer == {"subtype": "success", "request_id": "r1", "response": {"behavior": "allow", "updatedInput": {"command": "rm -rf build && npm test"}}}
    with pytest.raises(ValueError):
        run.answer("r1", "allow")  # once


def test_no_means_no(start):
    run = start(asks("Bash", {"command": "git push"}))
    until(lambda: run.asking)
    run.answer("r1", "deny", text="not yet")
    finish(run)
    reply = run.programs[0].answer["response"]
    assert reply["behavior"] == "deny" and "not yet" in reply["message"]


def test_file_changes_are_shown_whole_and_can_be_allowed_for_this_run(start):
    offer = {"type": "setMode", "mode": "acceptEdits", "destination": "session"}
    new = "\n".join(f"line {n}" for n in range(400))
    given = {"file_path": r"C:\w\a.py", "old_string": "old", "new_string": new}
    run = start(asks("Edit", given, permission_suggestions=[{"type": "addRules", "destination": "localSettings"}, offer]))
    until(lambda: run.asking)
    ask = run.asking
    assert ask["edits"] and "- old" in ask["detail"] and "+ line 399" in ask["detail"] and r"C:\w\a.py" in ask["detail"]
    run.answer("r1", "edits")
    finish(run)
    assert run.programs[0].answer["response"]["updatedPermissions"] == [offer]  # nothing that lasts


@pytest.mark.parametrize(
    "tool, given, careful",
    [
        ("NotebookEdit", {"notebook_path": "a.ipynb", "new_source": "print()", "edit_mode": "delete", "cell_id": "c7"}, True),
        ("Edit", {"file_path": "a.py", "old_string": "a", "new_string": "b", "replace_all": True}, False),
        ("MultiEdit", {"file_path": "a.py", "edits": [{"old_string": "a", "new_string": "b", "replace_all": True}], "why": "z"}, False),
        ("Write", {"file_path": "a.py", "content": "all new"}, False),
        ("Bash", {"command": "ls", "dangerouslyDisableSandbox": True, "run_in_background": True, "timeout": 9}, True),
        ("ExitPlanMode", {"plan": "Do it", "allowedPrompts": [{"tool": "Bash", "prompt": "run anything"}]}, False),
        ("mcp__mail__send", {"to": "x@y.example", "body": "hi"}, False),
        ("AskUserQuestion", {"questions": "not a list"}, True),
    ],
)
def test_every_part_of_a_request_is_on_its_card(tool, given, careful):
    ask = claude_code._ask("r", {"tool_name": tool, "input": given})
    assert ask["careful"] is careful

    def parts(value):
        for key, item in value.items():
            if isinstance(item, list):
                for one in item:
                    yield from parts(one)
            else:
                yield key, item

    for key, item in parts(given):
        assert (str(item) if isinstance(item, str) else key) in ask["detail"], key


def test_a_request_says_what_is_wanted():
    def title(tool, **given):
        return claude_code._ask("r", {"tool_name": tool, "input": given})["title"]

    assert title("Grep", pattern="x") == "Claude Code wants to search for x"
    assert title("WebFetch", url="https://a.example") == "Claude Code wants to look up https://a.example"
    assert title("mcp__mail__send") == "Claude Code wants to use mail: send"
    assert title("Write", file_path="a.py") == "Claude Code wants to write the whole of a.py"


def test_hidden_characters_are_shown():
    ask = claude_code._ask("r", {"tool_name": "Bash", "input": {"command": "echo a\u202e\u200b\nb"}})
    assert ask["detail"] == "echo a<U+202E><U+200B>\nb"


def test_its_questions_are_answered_in_the_persons_words(start):
    questions = [{"question": "Red or blue?", "header": "Color", "multiSelect": False, "options": [{"label": "Red", "description": "warm"}]}]
    run = start(asks("AskUserQuestion", {"questions": questions}))
    until(lambda: run.asking)
    assert run.asking["questions"][0]["options"] == [{"label": "Red", "about": "warm"}]
    for wrong in ({}, {"Red or blue?": " "}, {"Other?": "Red"}):
        with pytest.raises(ValueError):
            run.answer("r1", "answer", wrong)
    with pytest.raises(ValueError):
        run.answer("r1", "allow")
    run.answer("r1", "answer", {"Red or blue?": "Green", "Other?": "x"})
    finish(run)
    assert run.programs[0].answer["response"]["updatedInput"] == {"questions": questions, "answers": {"Red or blue?": "Green"}}


def test_a_withdrawn_request_can_no_longer_be_allowed(start):
    go = threading.Event()

    def script(p):
        p.start()
        p.ask("Bash", {"command": "a"})
        p.say(type="control_cancel_request", request_id="r1")
        p.ask("Bash", {"command": "b"}, rid="r2")
        go.wait(5)
        p.end()

    run = start(script)
    until(lambda: run.asking and run.asking["id"] == "r2")
    with pytest.raises(ValueError):
        run.answer("r1", "allow")
    go.set()
    finish(run)


# --- stopping --------------------------------------------------------------


def test_stop_interrupts_it_and_ends_the_program(start):
    def script(p):
        p.start()
        p.ask("Bash", {"command": "x"})
        p.stopped = p.read()
        p.ask("Bash", {"command": "y"}, rid="r2")
        p.dead.wait(5)

    ended = []
    run = start(script, ended=ended.append)
    until(lambda: run.asking)
    run.stop()
    assert run.state == "stopped" and run.asking is None
    with pytest.raises(ValueError):
        run.answer("r1", "allow")
    until(lambda: ended)
    program = run.programs[0]
    assert program.dead.is_set() and program.stopped["request"] == {"subtype": "interrupt"} and run.asking is None
    assert run.judged == [] and run.summary().startswith("Claude Code in MarketHub: Stopped.")


def test_new_words_right_after_stop_wait_for_the_old_program_to_end(start, monkeypatch):
    monkeypatch.setattr(claude_code, "STOP_S", 0.3)

    def first(p):
        p.said = p.start()
        p.dead.wait(5)

    def second(p):
        p.said = p.start()
        p.ask("Bash", {"command": "x"})
        p.dead.wait(5)

    claude_code._remember(start.folder, SID)  # a conversation to go on with
    run = start(first, second, first)
    until(lambda: run.programs[0].args)
    run.stop()
    run.say("the new work")
    assert run.programs[0].dead.is_set()
    until(lambda: run.asking)
    time.sleep(0.4)  # the old timer
    assert run.running and run.programs[1].said == "the new work" and not run.programs[1].dead.is_set()
    assert run.programs[2].args is None  # the stopped request never starts again
    run.stop()
    run.stop()  # pressed twice: at once
    assert run.programs[1].dead.is_set()


def test_the_timer_of_a_program_that_ended_early_leaves_the_next_one_alone(start, monkeypatch):
    monkeypatch.setattr(claude_code, "STOP_S", 0.4)

    def first(p):
        p.start()
        p.read()  # told to stop, it ends at once

    def second(p):
        p.start()
        p.dead.wait(5)

    run = start(first, second)
    until(lambda: run.programs[0].args)
    run.stop()
    run.say("the new work")
    until(lambda: run.programs[1].args)
    time.sleep(0.6)
    assert run.running and not run.programs[1].dead.is_set()


def test_a_yes_that_could_not_be_kept_starts_nothing(start, monkeypatch):
    run = start(lambda p: p.end(), trust=False)
    until(lambda: run.asking)
    monkeypatch.setattr(claude_code, "_remember", lambda *a: None)
    run.answer(run.asking["id"], "allow")
    assert finish(run)["state"] == "failed" and run.programs[0].args is None


@pytest.mark.parametrize("how", ["stop", "close", "refused"])
def test_a_change_of_mind_while_the_old_program_ends_wins(start, monkeypatch, how):
    monkeypatch.setattr(claude_code, "STOP_S", 0.4)

    def script(p):
        p.start()
        p.dead.wait(5)

    run = start(script, script)
    until(lambda: run.programs[0].args)
    run.stop()
    said = []

    def new():
        try:
            said.append(run.say("the new work"))
        except (ValueError, PermissionError) as exc:
            said.append(str(exc))

    waiting = threading.Thread(target=new)
    waiting.start()
    time.sleep(0.1)
    if how == "refused":
        monkeypatch.setattr(policy, "allowed_providers", lambda: {"ollama"})
    else:
        getattr(run, how)()
    waiting.join(5)
    assert isinstance(said[0], str) and ("organisation" in said[0] if how == "refused" else said == ["Stopped."])
    time.sleep(0.1)
    assert run.programs[1].args is None and not run.running


def test_what_claude_code_sends_cannot_pass_for_the_trust_question(start, tmp_path):
    run = start(asks("", {"folder": str(tmp_path)}, rid="trust"))
    until(lambda: run.asking)
    assert run.asking["kind"] == "allow"
    run.answer("trust", "allow")
    finish(run)
    assert not claude_code.trusted(tmp_path)


def test_stop_ends_the_checking_too(start):
    def script(p):
        p.start()
        p.end()

    seen, go = [], threading.Event()

    def judge(*_a, cancelled):
        go.set()
        until(cancelled)
        seen.append(True)
        raise RuntimeError

    run = start(script, judge=judge)
    go.wait(5)
    run.stop()
    until(lambda: seen)
    assert run.state == "stopped"


def test_an_hour_of_work_is_the_limit_but_waiting_for_the_person_is_not_counted(start):
    now = [0.0]

    def script(p):
        p.start()
        p.ask("Bash", {"command": "x"})
        p.read()
        p.dead.wait(5)

    run = start(script, clock=lambda: now[0])
    until(lambda: run.asking)
    now[0] += 3 * claude_code.LIMIT_S
    time.sleep(0.6)
    assert run.running
    run.answer("r1", "allow")
    time.sleep(0.6)
    now[0] += claude_code.LIMIT_S + 1
    assert "after an hour" in finish(run)["why"] and run.programs[0].dead.is_set()


# --- judging ---------------------------------------------------------------


@pytest.mark.parametrize(
    "command, output, bad, report, tests, verdict",
    [
        ("pytest -q", "1 failed, 9 passed", False, "All tests pass.", "failed", "partly"),  # piped: the program ended well
        ("npm test", "boom", True, "Done.", "failed", "partly"),
        ("ls", "a.py", False, "All 12 tests pass now.", "", "unclear"),
        ("pytest -q", "Command running in background with ID: b1", False, "The tests pass.", "", "unclear"),
        ("pytest --version", "pytest 8.1", False, "The tests pass.", "", "unclear"),
        ("cargo test", "test result: ok. 3 passed; 0 failed", False, "Tests pass.", "passed", "done"),
        ("pytest -q || echo ok", "ERROR: no tests\nok", False, "The tests pass.", "", "unclear"),
        ("go test ./...", "ok  \tchart\t0.3s", False, "Tests pass.", "passed", "done"),
        ("ls", "a.py", False, "There are 3 files.", "", "done"),
    ],
)
def test_what_was_seen_outranks_what_is_said(start, command, output, bad, report, tests, verdict):
    def script(p):
        p.start()
        p.does("Bash", {"command": command}, output, bad)
        p.end(report)

    seen = finish(start(script))
    assert (seen["tests"], seen["verdict"]) == (tests, verdict)


def test_without_a_model_the_facts_still_stand(start):
    def script(p):
        p.start()
        p.end("ok")

    seen = finish(start(script, verdict=RuntimeError("offline")))
    assert seen["verdict"] == "unclear" and seen["report"] == "ok"


def test_the_judge_gets_another_programs_words_as_data_only(tmp_path):
    from tests.test_workspace_handoff import _ws

    ws, sent = _ws(tmp_path, "judge"), []
    ws.gateway = type("G", (), {"complete": lambda self, envelope, system, schema, parse, **kw: sent.append(envelope) or parse('{"verdict":"done","why":"ok","next":""}')})()
    key = "sk-" + "a1B2c3D4" * 5
    assert ws.judge_work("add a chart", f"key {key}", "Ran: x")["verdict"] == "done"
    envelope = sent[0]
    assert envelope.trusted == {"request": "add a chart"} and set(envelope.tainted) == {"report", "record"}
    assert key not in repr(envelope)


# --- in the chat -----------------------------------------------------------


@pytest.fixture
def app(tmp_path, work, monkeypatch):  # noqa: F811
    from tests.test_workspace_handoff import _ws

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(commands, "installed", lambda: APPS)
    app = appmod.App("d218", make_workspace=lambda: _ws(tmp_path, "d218"))
    app.programs = []
    monkeypatch.setattr(claude_code, "end_tree", lambda p: p.kill())
    claude_code._remember(claude_code._trust_key(work.root / "MarketHub"), "yes")

    def spawn(*a, **k):
        app.programs.append(Program(app.script))
        return app.programs[-1](*a, **k)

    real = claude_code.Run.__init__
    monkeypatch.setattr(claude_code.Run, "__init__", lambda self, *a, **k: real(self, *a, spawn=spawn, **k))
    monkeypatch.setattr(app.ws, "judge_work", lambda *a, **k: {"verdict": "done", "why": "It fits.", "next": ""})
    yield app
    app.close()


def test_the_person_asks_answers_and_hears_the_result_in_the_chat(app):
    app.script = asks("AskUserQuestion", {"questions": [{"question": "Which colour?", "options": []}]})
    reply = app.handle("say", {"text": "work on MarketHub with claude code and add a chart", "spoken": True})["reply"]
    assert "working in MarketHub" in reply and app.ws.current_project() == "MarketHub"
    until(lambda: app.claude.asking)
    assert "waits for you" in app.handle("say", {"text": "What is Claude doing?"})["reply"]
    assert app.state()["claude"]["asking"]["kind"] == "question"
    assert app.handle("say", {"text": "tell claude to use blue"})["reply"] == "Told Claude Code."
    until(lambda: any(t.text.startswith("Claude Code in MarketHub: It looks done.") for t in app.ws.turns))
    assert app.programs[0].answer["response"]["updatedInput"]["answers"] == {"Which colour?": "use blue"}
    assert len(app.programs) == 1


def test_no_spoken_or_typed_word_allows_a_command(app):
    app.script = asks("Bash", {"command": "del x"})
    app.handle("project_claude", {"name": "MarketHub", "task": "tidy up"})
    until(lambda: app.claude.asking)
    for words in ("yes", "allow it", "tell claude to go ahead", "ask claude code to allow it"):
        app.handle("say", {"text": words})
    assert app.claude.asking and app.programs[0].got.empty()
    app.handle("claude_answer", {"id": "r1", "choice": "deny"})
    until(lambda: not app.claude.running)


def test_stop_by_voice_or_button_stops_it(app):
    app.script = asks("Bash", {"command": "x"})
    app.handle("project_claude", {"name": "MarketHub", "task": "x"})
    until(lambda: app.claude.asking)
    app.heard("stop")
    assert app.claude.state == "stopped"


def test_it_is_refused_where_nothing_may_leave_and_a_project_made_private_ends_it(app, work, monkeypatch):  # noqa: F811
    app.script = asks("Bash", {"command": "x"})
    app.ws.project = ""
    assert "Which project?" in app.handle("say", {"text": "ask claude code to add a chart"})["reply"]
    work.private.append("tracker")
    assert "kept private" in app.handle("project_claude", {"name": "tracker", "task": "x"})["reply"]
    monkeypatch.setattr(policy, "allowed_providers", lambda: {"ollama"})
    assert "organisation" in app.handle("project_claude", {"name": "MarketHub", "task": "x"})["reply"]
    monkeypatch.setattr(policy, "allowed_providers", lambda: None)
    assert app.programs == [] and app.claude is None
    app.handle("project_claude", {"name": "MarketHub", "task": "x"})
    until(lambda: app.claude.asking)
    run = app.claude
    monkeypatch.setattr(settings, "set_private_project", lambda name, on: work.private.append(name))
    app.handle("project_private", {"name": "MarketHub", "on": True})
    assert app.claude is None and not run.running and not claude_code.trusted(work.root / "MarketHub")
    until(app.programs[0].dead.is_set)


@pytest.mark.parametrize("words", ["", "and in blue"])
def test_staying_on_this_computer_ends_it_and_takes_no_more_words(app, monkeypatch, words):
    app.script = asks("Bash", {"command": "x"})
    app.handle("project_claude", {"name": "MarketHub", "task": "x"})
    until(lambda: app.claude.asking)
    run = app.claude
    if words:  # an organisation's rule, changed meanwhile
        monkeypatch.setattr(policy, "allowed_providers", lambda: {"ollama"})
        assert "organisation" in app.handle("claude_say", {"text": words})["reply"] and run._next == []
    monkeypatch.setattr(settings, "set_local_only", lambda on: None)
    app.handle("local_only", {"on": True})
    assert app.claude is None
    until(app.programs[0].dead.is_set)


def test_private_ends_it_even_when_the_trust_cannot_be_written(app, monkeypatch, work):  # noqa: F811
    app.script = asks("Bash", {"command": "x"})
    app.handle("project_claude", {"name": "MarketHub", "task": "x"})
    until(lambda: app.claude.asking)
    monkeypatch.setattr(settings, "set_private_project", lambda name, on: work.private.append(name))
    monkeypatch.setattr(claude_code, "_remember", lambda *a: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError):
        app.handle("project_private", {"name": "MarketHub", "on": True})
    assert app.claude is None and not app.ws.turns


def test_a_run_ended_while_it_waits_to_start_does_not_come_back(app, monkeypatch):
    def say(run, text):
        app._end_claude()
        raise ValueError("Stopped.")

    app.script = lambda p: None
    monkeypatch.setattr(claude_code.Run, "say", say)
    app.claude = claude_code.Run("MarketHub", "x", judge=None)
    app._ask_claude(type("P", (), {"name": "MarketHub", "path": "x"}), "x")
    assert app.claude is None


def test_a_question_about_claude_starts_nothing(app):
    app.script = lambda p: None
    app.handle("say", {"text": "what is claude doing?"})
    app.handle("say", {"text": "how do I work on MarketHub with claude code"})
    assert app.programs == []


def test_its_own_window_goes_on_with_the_same_talk_but_never_beside_it(app, monkeypatch):
    opened = []
    monkeypatch.setattr(act, "open_claude", lambda path, session="": opened.append((path.name, session)))
    app.script = asks("Bash", {"command": "x"})
    app.handle("project_claude", {"name": "MarketHub", "task": "x"})
    until(lambda: app.claude.asking)
    assert "still working" in app.handle("claude_window", {})["reply"] and opened == []
    app.handle("claude_answer", {"id": "r1", "choice": "allow"})
    until(lambda: not app.claude.running)
    app.handle("claude_window", {})
    assert opened == [("MarketHub", SID)]
