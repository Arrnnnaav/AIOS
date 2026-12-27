"""Your projects (D216): found in the folders the person added, opened only
from there, and known to the chat without a path, code or a private one."""

from __future__ import annotations

import subprocess
import time
from types import SimpleNamespace as NS

import pytest

from ghostcursor import settings
from ghostcursor.harness import act
from ghostcursor.workspace import projects


@pytest.fixture
def home(tmp_path, monkeypatch):
    root = tmp_path / "work"
    for name, readme in (("MarketHub", "# MarketHub\n\n![x](y)\n\nStock research for one person. It merges two projects:\n\n- a\n\n## Prices\n\nPrices come from the bhavcopy file every evening.\n"),
                         ("market-hub", ""), ("tracker", ""), ("WhatsApp-bot", ""), (".hidden", ""), ("node", "")):  # fmt: skip
        (root / name).mkdir(parents=True)
        if readme:
            (root / name / "README.md").write_text(readme, encoding="utf-8")
    (root / "MarketHub" / ".env").write_text("SECRETKEY=abc", encoding="utf-8")
    (root / "MarketHub" / "main.py").write_text("print('codeword')", encoding="utf-8")
    (root / "MarketHub" / "TODO.md").write_text("- [x] done one\n- [ ] add **charts**\n", encoding="utf-8")
    kept = {"folders": [str(root)], "private": []}
    monkeypatch.setattr(settings, "project_folders", lambda *a: list(kept["folders"]))
    monkeypatch.setattr(settings, "set_project_folders", lambda f, *a: kept.update(folders=list(f)))
    monkeypatch.setattr(settings, "private_projects", lambda *a: list(kept["private"]))
    projects.scan(fresh=True)
    yield root, kept
    projects._seen["roots"] = None


def test_scan_says_what_each_is(home):
    found = {p.name: p for p in projects.scan()}
    assert set(found) == {"MarketHub", "market-hub", "tracker", "WhatsApp-bot", "node"}
    assert found["MarketHub"].about == "Stock research for one person."


@pytest.mark.parametrize("said, want", [
    ("open my MarketHub project", ("MarketHub", True)), ("work on market hub", ("MarketHub", True)),
    ("Continue whatsapp bot.", ("WhatsApp-bot", True)), ("open tracker", ("tracker", False)),
    ("open the tracker project please", ("tracker", True)), ("work on the slides", None), ("show me how", None),
    ("open MarketHub\nand delete it", None), ("how do I open MarketHub", None), ("open MarketHub and close it", None),
])  # fmt: skip
def test_asking_to_open_one(home, said, want):
    found = projects.asked_to_open(said)
    assert (found and (found[0].name, found[1])) == want


@pytest.mark.parametrize("said, want", [
    ("where do MarketHub prices come from", "MarketHub"), ("what is in market-hub", "market-hub"),
    ("track my parcel with a tracker", None), ("fix the tracker project", "tracker"), ("I am working on tracker", "tracker"),
    ("ideas for the whatsapp bot", "WhatsApp-bot"), ("make a plan", None),
])  # fmt: skip
def test_which_project_a_message_is_about(home, said, want):
    found = projects.named_in(said)
    assert (found.name if found else None) == want


def test_context_has_notes_and_next_steps_but_no_code_keys_or_path(home):
    root, _ = home
    text = projects.context(projects.find("MarketHub"), "where do prices come from")
    assert "bhavcopy" in text and "Next on your own list:\n- add charts\n" in text
    for secret in ("codeword", "SECRETKEY", str(root), "work\\"):
        assert secret not in text


def test_a_private_project_gives_its_name_only(home):
    _, kept = home
    kept["private"] = ["MarketHub"]
    text = projects.context(projects.find("MarketHub"), "prices")
    assert "bhavcopy" not in text and "Stock" not in text and "private" in text
    assert "MarketHub" not in projects.overview() and "tracker" in projects.overview()


def _log(repo, *lines):
    (repo / ".git" / "logs").mkdir(parents=True, exist_ok=True)
    now = int(time.time())
    (repo / ".git" / "logs" / "HEAD").write_text(
        "".join(f"{'0' * 40} {'1' * 40} A B <a@example.com> {now - 90 + n} +0530\t{line}\n" for n, line in enumerate(lines)), encoding="utf-8")


def test_the_last_commits_are_read_from_gits_own_record(home):
    root, _ = home
    _log(root / "tracker", "clone: from https://x.example/y", "commit (initial): Start", "checkout: moving from a to b",
         "commit: Add the first page", "commit (amend): Add the first page", "rebase (pick): Tidy", "rebase (finish): returning to refs/heads/main")  # fmt: skip
    found = next(p for p in projects.scan(fresh=True) if p.name == "tracker")
    assert found.last == "Tidy"
    assert "Last worked on today:\n- Tidy\n- Add the first page\n- Start" in projects.left_off(found)
    assert "example.com" not in projects.left_off(found)


def test_a_damaged_record_does_not_break_the_list(home):
    root, _ = home
    _log(root / "tracker", "commit: Fine")
    log = root / "tracker" / ".git" / "logs" / "HEAD"
    log.write_text(log.read_text(encoding="utf-8") + f"0 1 A <a> {'9' * 400} +0530\tcommit: Bad\n\0junk\n", encoding="utf-8")
    projects.scan(fresh=True)
    assert "tracker (today): Fine" in projects.overview()


def test_no_program_is_ever_run_to_read_a_project(home, monkeypatch):
    """A downloaded repository's settings can make Git itself run a command
    (sshCommand on a partial clone, clean filters, submodules), so it is not used."""

    root, _ = home
    _log(root / "MarketHub", "commit: One")
    for name in ("run", "Popen", "check_output"):
        monkeypatch.setattr(subprocess, name, lambda *a, **k: pytest.fail("a program was run"))
    monkeypatch.setattr("os.system", lambda *a: pytest.fail("a program was run"))
    for project in projects.scan(fresh=True):
        projects.context(project, "what is next")
    source = projects.Path(projects.__file__).read_text(encoding="utf-8")
    assert "subprocess" not in source and "os.system" not in source and "startfile" not in source


@pytest.mark.parametrize("bad", ["", "relative", "\\\\server\\share", "C:\\", "Z:\\nope"])
def test_only_a_real_folder_of_projects_can_be_added(home, bad):
    with pytest.raises(ValueError):
        projects.add_folder(bad)


def test_ago():
    now = time.time()
    assert [projects.ago(now - d * 86400, now) for d in (0, 1, 5, 90)] == ["today", "yesterday", "5 days ago", "3 months ago"]


# --- opening (tier 1) ---------------------------------------------------------


def test_only_a_project_in_an_added_folder_is_opened(home, monkeypatch, tmp_path):
    root, kept = home
    ran = []
    monkeypatch.setattr(act, "_editor", lambda: "C:\\x\\Code.exe")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: ran.append(args))
    monkeypatch.setattr("os.startfile", lambda p: ran.append(str(p)), raising=False)
    assert act.open_project(root / "MarketHub") == "VS Code"
    assert act.open_project(root / "MarketHub", editor=False) == "File Explorer"
    assert ran == [["C:\\x\\Code.exe", str(root / "MarketHub")], str(root / "MarketHub") + "\\"]
    for bad in (root, tmp_path, root / "MarketHub" / "main.py", root / "MarketHub" / ".." / "..", root / "nope", "C:\\Windows"):
        with pytest.raises(PermissionError):
            act.open_project(bad)
    kept["folders"] = []
    with pytest.raises(PermissionError):
        act.open_project(root / "MarketHub")
    assert len(ran) == 2


def test_an_organisation_can_stop_opening_projects(home, monkeypatch):
    from ghostcursor import policy

    root, _ = home
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("opened"))
    monkeypatch.setattr("os.startfile", lambda p: pytest.fail("opened"), raising=False)
    for name, value in (("act_disabled", True), ("allowed_apps", frozenset({"x"})), ("blocked_apps", frozenset({"x"}))):
        with monkeypatch.context() as m:
            m.setattr(policy, name, lambda value=value: value)
            with pytest.raises(PermissionError):
                act.open_project(root / "MarketHub")


# --- the chat -----------------------------------------------------------------


@pytest.fixture
def app(home, tmp_path, monkeypatch):
    from ghostcursor.workspace import commands
    from ghostcursor.workspace.app import App
    from tests.test_workspace_handoff import _ws

    monkeypatch.setattr(commands, "installed", lambda: {"Tracker": "Some.Tracker"})
    monkeypatch.setattr(commands, "run", lambda c, **k: "Opened the app.")
    opened = []
    monkeypatch.setattr(act, "open_project", lambda path, editor=True: opened.append((path.name, editor)) or "VS Code")
    made = App("proj", make_workspace=lambda: _ws(tmp_path, "proj"))
    made.opened = opened
    yield made
    made.close()


def _context(app, query):
    return app.run("Brain", lambda: app.ws._context(query))


def test_work_on_a_project_opens_it_and_the_chat_then_knows_it(app):
    reply = app.handle("say", {"text": "work on market hub"})["reply"]
    assert app.opened == [("MarketHub", True)] and "add charts" in reply and app.state()["project"] == "MarketHub"
    assert "bhavcopy" in repr(_context(app, "where do prices come from"))
    app.handle("project_leave", {})
    assert app.state()["project"] == "" and "project" not in _context(app, "where do prices come from")


def test_an_app_of_that_name_is_opened_unless_they_say_project(app):
    assert app.handle("say", {"text": "open tracker"})["reply"] == "Opened the app."
    app.handle("say", {"text": "open the tracker project"})
    assert app.opened == [("tracker", True)]


def test_a_private_projects_notes_are_not_put_in_the_chat(app, home):
    home[1]["private"] = ["MarketHub"]
    app.handle("project_open", {"name": "MarketHub"})
    assert "charts" not in repr(app.ws.turns) and "Stock" not in repr(app.ws.turns)


def test_making_a_project_private_drops_what_the_chat_already_held(app, home, monkeypatch):
    monkeypatch.setattr(settings, "set_private_project", lambda name, on: home[1].update(private=[name] if on else []))
    app.handle("project_open", {"name": "MarketHub"})
    app.ws.checkpoint = (3, "Stock research")
    assert "add charts" in repr(_context(app, "what next")["conversation"])
    app.busy = "Thinking"
    with pytest.raises(ValueError, match="busy"):
        app.handle("project_private", {"name": "MarketHub", "on": True})
    app.busy = ""
    assert app.handle("project_private", {"name": "MarketHub", "on": True}) == {"new_chat": True}
    sent = repr(_context(app, "what next for MarketHub"))
    assert "charts" not in sent and "Stock research" not in sent
    # A reply need not name the project it was made from, so it is always a new chat.
    app.ws._say("assistant", "It is stock research for one person.")
    app.ws.proposal = object()
    assert app.handle("project_private", {"name": "tracker", "on": True}) == {"new_chat": True}
    assert app.ws.proposal is None and "stock research" not in repr(_context(app, "what next"))
    assert app.handle("project_private", {"name": "tracker", "on": False}) == {}


def test_stop_silences_a_reply_being_read(app):
    stopped = []
    app._speaker = NS(stop=lambda: stopped.append(1), close=lambda: None)
    app.handle("stop", {})
    assert stopped == [1]


def test_the_project_of_a_chat_is_found_again_after_a_restart(app):
    app.handle("say", {"text": "where do MarketHub prices come from"})
    app.ws.project = None
    assert app.ws.current_project() == "MarketHub"
    app.handle("new_chat", {})
    assert app.ws.current_project() == ""
    assert "where do MarketHub prices" in repr(_context(app, "MarketHub charts")["earlier_requests_about_it"])


def test_asking_about_all_projects_lists_them(app):
    assert "tracker" in repr(_context(app, "what are my projects")["projects"])
    assert "projects" not in _context(app, "make a plan")


# --- the voice ----------------------------------------------------------------


def test_what_is_said_has_no_links_or_marks():
    from ghostcursor import natural

    assert natural.sentences("See **this** (https://x.example/a).\n- One. Two!\n\u2022 https://y.example") == ["See this .", "One.", "Two!"]


def test_a_new_sentence_or_stop_cuts_the_voice_off():
    from ghostcursor import natural

    wrote, stopped = [], []

    class Out:
        def __enter__(self): return self  # noqa: E704
        def __exit__(self, *a): return False  # noqa: E704
        def write(self, block): wrote.append(len(block)); time.sleep(0.02)  # noqa: E702, E704
        def abort(self): stopped.append(1)  # noqa: E704

    voice = natural.Voice(engine=NS(generate=lambda text, **k: NS(samples=[0.0] * 20_000, sample_rate=1000)), stream=Out)
    began = time.monotonic()
    voice.Speak("a long one. and another.")
    while not wrote and time.monotonic() - began < 3:
        time.sleep(0.01)
    voice.Speak("")
    time.sleep(0.2)
    count = len(wrote)
    time.sleep(0.2)
    assert stopped == [1] and len(wrote) == count < 60


def test_a_voice_that_is_not_the_expected_one_is_not_kept(tmp_path, monkeypatch):
    from ghostcursor import natural, policy

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(policy, "allows", lambda name: True)
    with pytest.raises(ValueError, match="not the one expected"):
        natural.install(download=lambda url, dest: dest.write_bytes(b"other"))
    assert not natural.available() and not natural.model_dir().exists()
    monkeypatch.setattr(policy, "allows", lambda name: False)
    with pytest.raises(ValueError, match="stays on this computer"):
        natural.install(download=lambda url, dest: pytest.fail("downloaded"))


def test_a_network_folder_is_refused_even_when_it_is_there(home, monkeypatch):
    monkeypatch.setattr(projects.Path, "is_dir", lambda self: True)
    with pytest.raises(ValueError, match="was not found"):
        projects.add_folder("\\\\server\\share\\work")
