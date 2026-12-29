"""Your projects (D216): found in the folders the person added, opened only
from there, and known to the chat without a path, code or a private one."""

from __future__ import annotations

import _winapi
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
    kept["connected"] = []
    monkeypatch.setattr(settings, "connected_projects", lambda *a: list(kept["connected"]))
    monkeypatch.setattr(settings, "set_connected_projects", lambda f, *a: kept.update(connected=list(f)))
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


# --- a folder connected from the bar (D219) -----------------------------------


@pytest.fixture
def shop(home, tmp_path):
    folder = tmp_path / "elsewhere" / "Shop"
    for name, text in (
        ("README.md", "# Shop\n\nA small shop for handmade candles.\n"), ("cart.py", "def discount(total):\n    return total * 0.9\n"),
        ("db.py", "URL = 'postgres://bob:pw12345@db/shop'  # discount\n"), (".env", "discount=envword"), ("settings.json", "discount jsonword"),
        ("api_key.py", "discount = 'keyword'"), ("customers.csv", "discount csvword"), ("node_modules/x.js", "discount moduleword"),
        (".git/hooks.py", "discount gitword"), ("web/page.js", "// nothing here\n"),
    ):  # fmt: skip
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")
    return folder


def test_a_connected_folder_is_known_with_its_code_but_never_its_secrets(app, home, shop):
    reply = app.handle("project_connect", {"folder": str(shop)})["reply"]
    assert reply.startswith("Connected Shop.") and "handmade candles" in reply and app.ws.project == "Shop"
    sent = repr(_context(app, "how is the discount worked out"))
    assert "total * 0.9" in sent and "web/page.js" in sent
    for hidden in ("envword", "jsonword", "keyword", "csvword", "moduleword", "gitword", "pw12345", "api_key.py", "elsewhere"):
        assert hidden not in sent
    home[1]["private"] = ["Shop"]
    sent = repr(_context(app, "how is the discount worked out"))
    assert "total * 0.9" not in sent and "cart.py" not in sent


def test_code_is_read_only_in_a_connected_folder(app):
    app.handle("project_open", {"name": "MarketHub"})
    assert "codeword" not in repr(_context(app, "print the codeword")) and "main.py" not in repr(_context(app, "main"))


def test_a_link_in_a_connected_folder_is_not_followed(app, home, shop, tmp_path):
    (tmp_path / "mine").mkdir()
    (tmp_path / "mine" / "diary.md").write_text("discount diaryword", encoding="utf-8")
    _winapi.CreateJunction(str(tmp_path / "mine"), str(shop / "linked"))
    app.handle("project_connect", {"folder": str(shop)})
    assert "diary" not in repr(_context(app, "how is the discount worked out"))


def test_what_can_be_connected(home, shop, tmp_path):
    root, kept = home
    for bad in ("", "Shop", "C:\\", "\\\\server\\share", str(shop / "cart.py"), str(projects.Path.home())):
        with pytest.raises(ValueError):
            projects.connect(bad)
    assert kept["connected"] == []
    assert projects.connect(str(shop)).connected and projects.connect(str(shop)).name == "Shop"
    assert projects.connect(str(root / "MarketHub")).connected  # in an added folder: its files may now be read too
    assert [p.name for p in projects.scan()].count("MarketHub") == 1 and len(kept["connected"]) == 2
    twin = tmp_path / "other" / "shop"
    twin.mkdir(parents=True)
    with pytest.raises(ValueError, match="already have"):
        projects.connect(str(twin))
    projects.remove_folder(str(shop))
    assert projects.find("Shop") is None


def test_a_folder_that_only_holds_projects_is_added_as_one(home, tmp_path):
    for name in ("One", "Two"):
        (tmp_path / "all" / name).mkdir(parents=True)
        (tmp_path / "all" / name / "README.md").write_text("x", encoding="utf-8")
    assert projects.connect(str(tmp_path / "all")) == 2
    assert home[1]["connected"] == [] and str(tmp_path / "all") in home[1]["folders"]


def test_only_the_connected_folder_itself_is_opened(home, shop, monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(act, "_editor", lambda: "C:\\x\\Code.exe")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **k: ran.append(args[1]))
    with pytest.raises(PermissionError):
        act.open_project(shop)
    projects.connect(str(shop))
    act.open_project(shop)
    assert ran == [str(shop.resolve())]
    for bad in (shop.parent, shop / "web", shop / "cart.py", tmp_path):
        with pytest.raises(PermissionError):
            act.open_project(bad)
    # Moved away, and a link to another folder put in its place: not it.
    shop.rename(shop.parent / "Old")
    _winapi.CreateJunction(str(tmp_path), str(shop))
    with pytest.raises(PermissionError):
        act.open_project(shop)
    assert len(ran) == 1


def _sent(text):
    from ghostcursor.workspace.session import tainted_chunks

    return tainted_chunks("project_notes", text)[0]


@pytest.mark.parametrize("line", [
    "define( 'DB_PASSWORD', 'correct-Horse7!' );", "'password' => 'correct-Horse7!',", 'password := "correct-Horse7!"',
    "const password: string = 'correct-Horse7!'", "os.environ.setdefault('DB_PASSWORD', 'correct-Horse7!')",
    "CREATE USER bob IDENTIFIED BY 'correct-Horse7!'", "password = os.getenv('X') or 'correct-Horse7!'",
    "password = (\n    'correct-Horse7!'\n)", "mysqli_connect(host, user, 'correct-Horse7!')", "# don't lose the password 'correct-Horse7!'",
    "$db = new mysqli('localhost', 'root', 'correct-Horse7!');", "$pdo = new PDO('x:host=localhost', 'root', 'correct-Horse7!');",
    "mysqldump -u root -pcorrect-Horse7! shop", "curl -u admin:correct-Horse7! https://x.example/api", "the password for staging: correct-Horse!",
    "Password for staging correct-Horse7!", "url = postgres://bob:correct-Horse7!@db.example.com/x",
])  # fmt: skip
def test_a_password_said_in_code_never_leaves(home, shop, line):
    (shop / "blog.php").write_text("the blog database\n" + line + "\ndone\n", encoding="utf-8")
    sent = _sent(projects.context(projects.connect(str(shop)), "which database does the blog use"))
    assert "From blog.php" in sent and "done" in sent and "Horse" not in sent


@pytest.mark.parametrize("name", ["wp-config.php", "settings.py", "apiKeys.ts", "stripeKeys.ts", "dbPassword.py", "config/db.php", "env.ts", "schema.sql"])
def test_a_settings_like_file_is_not_even_named(home, shop, name):
    (shop / name).parent.mkdir(exist_ok=True)
    (shop / name).write_text("zebra", encoding="utf-8")
    assert "zebra" not in projects.context(projects.connect(str(shop)), "zebra") and name not in projects.context(projects.find("Shop"), "x")


def test_a_private_project_stays_private_in_and_around_a_connected_folder(home, shop, monkeypatch):
    """Review of D219: a folder above it was connected."""

    root, kept = home
    (root / "MarketHub" / "src").mkdir()
    (root / "MarketHub" / "src" / "pay.py").write_text("salary = 1  # ashaword", encoding="utf-8")
    kept["private"] = ["MarketHub"]
    outer = root.parent / "outer"
    (outer / "deep" / "MarketHub").mkdir(parents=True)
    (outer / "deep" / "MarketHub" / "pay.py").write_text("salary = 1  # ashaword", encoding="utf-8")
    (outer / "a.py").write_text("salary = total", encoding="utf-8")
    said = projects.context(projects.connect(str(outer)), "salary")
    assert "a.py" in said and "ashaword" not in said and "MarketHub" not in said
    # Inside it: private too, for the chat, the overview and Claude Code.
    inside = projects.connect(str(root / "MarketHub" / "src"))
    assert projects.is_private("src") and "pay.py" not in projects.context(inside, "salary") and "src (" not in projects.overview()
    monkeypatch.setattr(settings, "local_only", lambda *a: False)
    monkeypatch.setattr(act, "_claude", lambda: "claude.exe")
    kept["connected"].append(str(root.resolve()))  # and the folder around it
    for folder in (root / "MarketHub", root / "MarketHub" / "src", root):
        with pytest.raises(PermissionError, match="MarketHub is kept private"):
            act.claude_ready(folder)
    assert act.claude_ready(root / "tracker")[1].name == "tracker"


def test_making_one_private_ends_claude_code_in_a_folder_around_it(app, home, monkeypatch):
    root, kept = home
    kept["connected"] = [str(root.resolve())]
    monkeypatch.setattr(settings, "set_private_project", lambda name, on: kept.update(private=[name]))
    ended = []
    monkeypatch.setattr(app, "_end_claude", lambda: ended.append(1))
    app.claude = NS(project="work", running=True, close=lambda *a: None)
    app.handle("project_private", {"name": "tracker", "on": True})
    assert ended == [1]


def test_the_search_ends_and_a_link_put_there_later_is_not_read(home, shop, tmp_path, monkeypatch):
    project = projects.connect(str(shop))
    monkeypatch.setattr(projects, "SEARCH_S", -1)
    assert "cart.py" not in projects.context(project, "discount")
    shop.rename(shop.parent / "Old")
    _winapi.CreateJunction(str(tmp_path), str(shop))
    projects.scan(fresh=True)
    assert projects.find("Shop") is None


def test_the_folder_all_users_are_in_cannot_be_connected(home):
    with pytest.raises(ValueError, match="whole drive"):
        projects.connect(str(projects.Path.home().parent))


@pytest.mark.parametrize("made", ["://" * 60_000, "\n".join(["://a:" * 199] * 190), "\n".join(["password " * 110] * 190), "x@" * 90_000], ids=["one", "addresses", "words", "mail"])
def test_a_hostile_file_cannot_hold_up_stop(home, shop, made):
    """Review of D219: the search holds the interpreter, so Stop with it."""

    (shop / "bundle.js").write_text("discount\n" + made, encoding="utf-8")
    project = projects.connect(str(shop))
    start = time.process_time()  # this process only: the machine may be busy
    assert "From bundle.js" in projects.context(project, "discount")
    assert time.process_time() - start < 2.5  # 11 s for the first before


def test_a_line_only_a_tool_writes_is_left_out():
    assert projects._masked("x" * (projects.MAX_LINE + 1) + "\nkept") == "kept"
