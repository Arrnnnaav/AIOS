"""Open, close and type as said (D215): only the person's own words, only
exactly such a command, and only what a click could do."""

from __future__ import annotations

import threading
from types import SimpleNamespace as NS

import pytest

from ghostcursor import policy
from ghostcursor.harness import act
from ghostcursor.workspace import commands

APPS = {
    "PowerPoint": "Office.PPT", "Word": "Office.WORD", "Excel": "Office.XL", "Notepad": "MS.Notepad",
    "Google Chrome": "Chrome", "Visual Studio Code": "VSCode", "Visual Studio Installer": "VSI", "Power Automate": "PA", "Bluetooth File Transfer": "BT",
    "Windows PowerShell": "PS", "Zoom Setup": "ZS", "Calculator": "Calc",
}  # fmt: skip


def said(text, **kw):
    found = commands.parse(text, apps=APPS, **kw)
    return found and [(c.kind, c.name, c.text) for c in found]


@pytest.mark.parametrize("text, want", [
    ("open PowerPoint", [("open", "PowerPoint", "")]),
    ("Please open power point.", [("open", "PowerPoint", "")]),  # as speech writes it
    ("open Word and Excel", [("open", "Word", ""), ("open", "Excel", "")]),
    ("hey bro, close chrome", [("close", "Google Chrome", "")]),
    ("close it", [("close", "", "")]),
    ("open notepad and type Hello, how are you", [("open", "Notepad", ""), ("type", "", "Hello, how are you")]),
    ("type 'I will open Word and close it'", [("type", "", "I will open Word and close it")]),
    ("type 'hello' then close it", [("type", "", "hello"), ("close", "", "")]),
    ('type "see you at 5" in Notepad', [("open", "Notepad", "if closed"), ("type", "", "see you at 5")]),
])  # fmt: skip
def test_what_is_a_command(text, want):
    assert said(text) == want


@pytest.mark.parametrize("text", [
    "how to open PowerPoint", "open the file menu", "close the tab", "start a plan for my trip", "turn on bluetooth",
    "open C:\\Windows\\System32\\cmd.exe", "open \\\\server\\share\\x.exe", "open file:///C:/x.exe", "open power",
    "open word and send it to Bob", "open notepad\nclose chrome", "should I open Word", "exit", "", "close Orbyn",
    "type hello\nworld", "close youtube", "open visual studio", "open install additional", "quit it", "exit this", "open zoom setups",
    # Questions that begin with the word (review of D215):
    "Type 'string' is not assignable to type 'number'", 'type "a" vs type "b"',
    "type 2 diabetes symptoms", "type 1 vs type 2 diabetes?", "type error in python", "type conversion in Excel",
])  # fmt: skip
def test_anything_else_is_an_ordinary_message(text):
    assert said(text) is None


def test_do_it_takes_how_to_as_the_request():
    assert said("how to turn on the powerpoint", do_it=True) == [("open", "PowerPoint", "")]
    assert said("how to type in Hindi", do_it=True) is None


def test_bare_typing_needs_do_it_or_the_voice():
    want = [("type", "", "hello there")]
    assert said("type hello there") is None
    assert said("type hello there", do_it=True) == want == said("type hello there", spoken=True)
    assert said("type two or type three?", spoken=True) is None


def test_a_goal_names_the_app_it_needs():
    assert commands.named_in("add page numbers in Word", APPS) == "Word"
    assert commands.named_in("write a word about photos", APPS) == ""


def test_windows_only_opens_apps_folders_and_web_pages(monkeypatch):
    opened = []
    monkeypatch.setattr("os.startfile", opened.append, raising=False)
    act.open_target("shell:AppsFolder\\X")
    for bad in ("C:\\x.exe", "\\\\server\\x.exe", "file:///C:/x.exe", "http://x.example", "ms-settings:", "cmd /c x"):
        with pytest.raises(PermissionError):
            act.open_target(bad)
    assert opened == ["shell:AppsFolder\\X"]


@pytest.mark.parametrize("kind", [OSError, PermissionError])
def test_a_failed_open_does_not_show_the_path(monkeypatch, kind):
    def fail(target):
        raise kind(13, "refused", target)

    monkeypatch.setattr("os.startfile", fail, raising=False)
    monkeypatch.setattr(commands, "windows", lambda: [])
    monkeypatch.setattr(act, "front_window", lambda: 0)
    apps = {"Acme Tool": "D:\\Clients\\BobSmith\\tool.exe"}
    said = commands.run(commands.parse("open Acme Tool", apps=apps), stop=lambda: False)
    assert said == "Windows could not open it."


def test_an_organisations_app_list_stops_opening(monkeypatch):
    monkeypatch.setattr("os.startfile", lambda t: pytest.fail("opened"), raising=False)
    for name, value in (("allowed_apps", frozenset({"winword.exe"})), ("blocked_apps", policy._Everything())):
        with monkeypatch.context() as m:
            m.setattr(policy, name, lambda value=value: value)
            with pytest.raises(PermissionError, match="limits which apps"):
                act.open_target("shell:AppsFolder\\X")


def test_a_command_line_is_never_closed(monkeypatch):
    from ghostcursor.harness import binding

    monkeypatch.setattr(act, "_user32", NS(PostMessageW=lambda *a: pytest.fail("closed")))
    monkeypatch.setattr(act, "_elevated", lambda pid=None: False)
    monkeypatch.setattr(binding, "identify", lambda h: binding.Identity(9, "windowsterminal.exe", ""))
    with pytest.raises(PermissionError, match="close it yourself"):
        act.close_window(5)


def test_guide_only_policy_opens_and_closes_nothing(monkeypatch):
    monkeypatch.setattr(policy, "act_disabled", lambda: True)
    monkeypatch.setattr("os.startfile", lambda t: pytest.fail("opened"), raising=False)
    monkeypatch.setattr(act, "_user32", NS(PostMessageW=lambda *a: pytest.fail("closed")))
    for do in (lambda: act.open_target("shell:AppsFolder\\X"), lambda: act.close_window(5)):
        with pytest.raises(PermissionError, match="guide, not act"):
            do()


def test_closing_asks_the_window_and_never_a_protected_one(monkeypatch):
    from ghostcursor.harness import binding

    sent = []
    monkeypatch.setattr(act, "_user32", NS(PostMessageW=lambda h, m, w, l: sent.append(m) or 1))
    monkeypatch.setattr(binding, "identify", lambda h: binding.Identity(9, "notepad.exe", ""))
    monkeypatch.setattr(act, "_elevated", lambda pid=None: False)
    act.close_window(5)
    assert sent == [0x0010]  # WM_CLOSE: the app may still ask about unsaved work
    monkeypatch.setattr(act, "_elevated", lambda pid=None: pid == 9)
    with pytest.raises(PermissionError, match="administrator"):
        act.close_window(5)
    monkeypatch.setattr(act, "_elevated", lambda pid=None: False)
    monkeypatch.setattr(binding, "denied", lambda exe: True)
    with pytest.raises(PermissionError, match="may not touch"):
        act.close_window(5)
    assert sent == [0x0010]


def test_the_desktop_and_taskbar_are_never_a_window_to_close(monkeypatch):
    import win32gui

    from ghostcursor.harness import binding

    names = {1: "Progman", 2: "Shell_TrayWnd", 3: "Notepad", 4: "Chrome_WidgetWin_1"}
    monkeypatch.setattr(binding, "bindable_windows", lambda: [
        NS(hwnd=1, executable="explorer.exe", title="Program Manager"), NS(hwnd=2, executable="explorer.exe", title="Taskbar"),
        NS(hwnd=4, executable="msedge.exe", title="Orbyn"), NS(hwnd=3, executable="notepad.exe", title="a - Notepad")])  # fmt: skip
    monkeypatch.setattr(win32gui, "GetClassName", names.get)
    assert [w.hwnd for w in commands.windows()] == [3]


def test_a_web_page_named_like_an_app_is_not_that_app():
    page = NS(executable="chrome.exe", title="Word - Google Chrome")
    assert not commands.is_window_of(page, "Word") and commands.is_window_of(page, "Google Chrome")
    assert commands.is_window_of(NS(executable="winword.exe", title="Report - Word"), "Word")
    for title in ("Word \u2014 Mozilla Firefox Private Browsing", "Word"):
        assert not commands.is_window_of(NS(executable="firefox.exe", title=title), "Word")
    code = NS(executable="code.exe", title="main.py - calculator - Visual Studio Code")
    assert not commands.is_window_of(code, "Calculator") and commands.is_window_of(code, "Visual Studio Code")


@pytest.fixture
def order(monkeypatch):
    """The real z-order rules over a pretend one: (window, title, plain)."""

    rows, front = [], [0]
    names = {1: ("winword.exe", "Salary Bob Smith - Word"), 2: ("zoom.exe", "Zoom"), 3: ("slack.exe", "bob - Slack")}
    monkeypatch.setattr(commands, "_order", lambda: rows)
    monkeypatch.setattr(commands, "_recent", [0, "", 0.0])
    monkeypatch.setattr(commands, "installed", lambda: APPS)
    monkeypatch.setattr(commands, "windows", lambda: [NS(hwnd=h, executable=names[h][0], title=names[h][1]) for h, _, _ in rows if h in names])
    monkeypatch.setattr(act, "front_window", lambda: front[0])
    monkeypatch.setattr(act, "is_own", lambda h: h == 50)
    return rows, front


def test_it_is_the_window_in_front_not_the_first_in_the_list(order):
    rows, front = order
    rows[:] = [(2, "Zoom", False), (1, "Salary Bob Smith - Word", True), (3, "bob - Slack", True)]
    front[0] = 1
    assert commands.current().hwnd == 1  # Zoom is pinned on top, Word is in use
    front[0] = 2
    assert commands.current().hwnd == 2


def test_with_orbyn_in_front_it_is_the_one_behind_but_never_a_hidden_one(order):
    rows, front = order
    rows[:] = [(50, "bar", True), (9, "Orbyn", True), (2, "Zoom", False), (3, "bob - Slack", True)]
    for front[0] in (9, 50):
        assert commands.current().hwnd == 3
    del rows[-1]  # minimised: not in the order at all
    with pytest.raises(ValueError, match="Click the window"):
        commands.current()


def test_a_protected_window_in_front_or_next_is_not_passed_over(order):
    rows, front = order
    rows[:] = [(9, "Orbyn", True), (77, "Vault", True), (3, "bob - Slack", True)]  # 77 is not one Orbyn may use
    for front[0] in (77, 9):
        with pytest.raises(ValueError, match="Click the window"):
            commands.current()
    rows[1], front[0] = (77, "Vault", False), 9  # pinned on top
    with pytest.raises(ValueError, match="Click the window"):
        commands.current()


def test_the_order_leaves_out_minimised_and_marks_pinned_windows(monkeypatch):
    import win32gui

    from ghostcursor.harness import binding

    monkeypatch.setattr(binding, "_visible_top_level", lambda: [(1, "a"), (2, "b"), (3, "c")])
    monkeypatch.setattr(win32gui, "IsIconic", lambda h: h == 1)
    monkeypatch.setattr(win32gui, "GetWindowLong", lambda h, i: 8 if h == 2 else 0)
    assert commands._order() == [(2, "b", False), (3, "c", True)]


def test_it_just_after_an_open_is_never_another_window(order, monkeypatch):
    """Found live: "open calculator", then "close it" closed the browser."""

    rows, front = order
    rows[:], front[0] = [(1, "Salary Bob Smith - Word", True), (2, "Zoom", True)], 1
    monkeypatch.setattr(act, "close_window", lambda h: pytest.fail("closed"))
    monkeypatch.setattr(commands, "_type", lambda *a: pytest.fail("typed"))
    monkeypatch.setattr(commands, "_recent", [2, "Zoom", commands.time.monotonic()])
    for text in ("close it", "type 'hi'"):
        assert "say the app's name" in commands.run(commands.parse(text, apps=APPS), stop=lambda: False)
    assert commands.current().hwnd == 1
    front[0] = 2
    assert commands.meant().hwnd == 2
    front[0] = 1
    commands._recent[2] -= commands.RECENT_S  # long ago: the window in front again
    assert commands.meant().hwnd == 1


def test_opened_is_said_of_its_own_window_first(desk, monkeypatch):
    here, _ = desk

    def launch(_target):
        here.insert(0, NS(hwnd=60, executable="slack.exe", title="bob - Slack"))
        threading.Timer(0.2, lambda: here.insert(1, NS(hwnd=61, executable="winword.exe", title="Word"))).start()

    monkeypatch.setattr(act, "open_target", launch)
    assert commands.open_app("Word", "shell:x", stop=lambda: False, certain=False) == 61


def test_a_reply_names_the_app_and_never_the_document(order, monkeypatch):
    rows, front = order
    rows[:], front[0] = [(1, "Salary Bob Smith - Word", True)], 1
    monkeypatch.setattr(act, "close_window", lambda h: rows.clear())
    assert commands.run(commands.parse("close it", apps=APPS), stop=lambda: False) == "Closed Word."


@pytest.fixture
def desk(monkeypatch):
    """A pretend desktop: open adds a window, close takes it away."""

    here, log = [NS(hwnd=1, executable="notepad.exe", title="a - Notepad")], []

    def launch(target):
        log.append(target)
        here.insert(0, NS(hwnd=len(log) + 10, executable="powerpnt.exe", title="PowerPoint"))

    monkeypatch.setattr(commands, "SETTLE_S", 0.2)
    monkeypatch.setattr(commands, "_recent", [0, "", 0.0])
    monkeypatch.setattr(commands, "current", lambda: here[0])
    monkeypatch.setattr(commands, "windows", lambda: list(here))
    monkeypatch.setattr(commands, "installed", lambda: APPS)
    monkeypatch.setattr(act, "front_window", lambda: here[0].hwnd if here else 0)
    monkeypatch.setattr(act, "open_target", launch)
    monkeypatch.setattr(act, "close_window", lambda h: here.remove(next(w for w in here if w.hwnd == h)))
    return here, log


def test_open_then_close_it_closes_what_was_opened(desk):
    here, log = desk
    assert commands.run(commands.parse("open PowerPoint and close it", apps=APPS), stop=lambda: False) == "Opened PowerPoint. Closed PowerPoint."
    assert log == ["shell:AppsFolder\\Office.PPT"] and [w.hwnd for w in here] == [1]
    assert commands._recent[:2] == [11, "PowerPoint"]


@pytest.mark.parametrize("rest", ["close it", "type hi"])
@pytest.mark.parametrize("comes", [None, "bob - Slack", "splash"])
def test_an_app_that_did_not_come_up_ends_the_rest(desk, monkeypatch, rest, comes):
    """Else the next command would hit whatever window is there."""

    here, _ = desk
    monkeypatch.setattr(commands, "OPEN_WAIT_S", 0.5)
    monkeypatch.setattr(act, "close_window", lambda h: pytest.fail("closed"))
    monkeypatch.setattr(commands, "_type", lambda *a: pytest.fail("typed"))

    def launch(_target):
        if comes == "splash":
            here.insert(0, NS(hwnd=60, executable="winword.exe", title="Word"))
            threading.Timer(0.1, lambda: here.pop(0)).start()
        elif comes:
            here.insert(0, NS(hwnd=60, executable="slack.exe", title=comes))

    monkeypatch.setattr(act, "open_target", launch)
    said = commands.run(commands.parse(f"open Word and {rest}", apps=APPS), stop=lambda: False)
    assert "did nothing more" in said


def test_stop_ends_it_before_anything_opens(desk):
    _, log = desk
    assert commands.run(commands.parse("open PowerPoint and Word", apps=APPS), stop=lambda: True) == "Stopped."
    assert log == []


def test_stop_is_read_before_closing_before_opening_and_while_waiting(desk, monkeypatch):
    here, log = desk
    assert commands.run(commands.parse("close it", apps=APPS), stop=lambda: True) == "Stopped." and len(here) == 1
    with pytest.raises(commands.Stopped):
        commands.open_app("Word", "shell:AppsFolder\\Office.WORD", stop=lambda: True)
    assert log == []
    monkeypatch.setattr(act, "open_target", log.append)  # no window ever comes
    monkeypatch.setattr(commands, "OPEN_WAIT_S", 3.0)
    assert commands.run(commands.parse("open Word", apps=APPS), stop=lambda: bool(log)) == "Stopped."


def test_nothing_is_typed_while_another_window_is_in_front(monkeypatch):
    monkeypatch.setattr(commands, "TYPE_WAIT_S", 0.0)
    monkeypatch.setattr(act, "front_window", lambda: 2)
    monkeypatch.setattr(act, "bring_forward", lambda h: None)
    monkeypatch.setattr(act, "perform", lambda *a, **k: pytest.fail("typed"))
    with pytest.raises(ValueError, match="Click where the words should go"):
        commands._type("hi", 1, lambda: False)


def test_uninstallers_and_orbyn_are_not_in_the_list():
    assert commands.offered("Word") and not commands.offered("Uninstall Word") and not commands.offered("Orbyn")


def test_what_is_not_open_is_said_and_ends_the_rest(desk):
    _, log = desk
    assert commands.run(commands.parse("close Excel then open Word", apps=APPS), stop=lambda: False) == "Excel is not open."
    assert log == []


def test_typing_goes_to_the_app_just_opened(desk, monkeypatch):
    typed = []
    monkeypatch.setattr(commands, "_type", lambda text, hwnd, stop: typed.append((text, hwnd)) or "Typed.")
    commands.run(commands.parse("open PowerPoint and type hi", apps=APPS), stop=lambda: False)
    assert typed == [("hi", 11)]


def test_a_chat_message_that_is_a_command_is_done_and_others_are_answered(tmp_path, monkeypatch):
    from ghostcursor.workspace.app import App
    from tests.test_workspace_handoff import _ws

    ran = []
    monkeypatch.setattr(commands, "installed", lambda: APPS)
    monkeypatch.setattr(commands, "run", lambda c, **k: ran.append(c) or "Opened Word.")
    app = App("cmd", make_workspace=lambda: _ws(tmp_path, "cmd"))
    try:
        assert app.handle("say", {"text": "open Word"})["reply"] == "Opened Word."
        assert [t.text for t in app.ws.turns] == ["open Word", "Opened Word."] and len(ran) == 1
        assert app.handle("say", {"text": "how to open Word"}).get("did") is None and len(ran) == 1
        assert app.handle("plan", {"text": "how to open Word", "mode": "do"})["did"] == "command" and len(ran) == 2
        told = app.handle("plan", {"text": "how to open Word", "mode": "guide"})["reply"]
        assert "Windows key" in told and len(ran) == 2  # Show me does nothing itself
    finally:
        app.close()


def test_a_blocked_reason_is_shown_but_a_control_name_is_not_saved(tmp_path, monkeypatch):
    from ghostcursor.harness import teach_live
    from ghostcursor.workspace.app import App
    from tests.test_workspace_handoff import _ws

    monkeypatch.setattr(commands, "installed", lambda: {})
    app = App("cmd3", make_workspace=lambda: _ws(tmp_path, "cmd3"))
    reason = ['step 1 would act on "Payroll Bob Smith.xlsx"']
    monkeypatch.setattr(teach_live, "run_model_teach", lambda *a, say, **k: say(f"[blocked] {reason[0]}") or 2)
    try:
        app.handle("plan", {"text": "tidy the sheet", "mode": "do"})
        plan = app.ws.teach_plan(1)
        assert "Bob Smith" in app._teach(1, plan, [], 5, True)  # on this screen, now
        assert "Bob Smith" not in app.ws.turns[-1].text and "blocked" in app.ws.turns[-1].text
        reason[0] = "stuck on step 1: no observed control fits this step"
        app._teach(1, plan, [], 5, True)
        assert app.ws.turns[-1].text.endswith("nothing on the screen matched this step")
    finally:
        app.close()


def test_a_plan_can_start_by_opening_its_app(tmp_path, monkeypatch):
    from ghostcursor.workspace.app import App
    from tests.test_workspace_handoff import _ws

    monkeypatch.setattr(commands, "installed", lambda: APPS)
    monkeypatch.setattr(commands, "windows", lambda: [])
    monkeypatch.setattr(commands, "window_for", lambda name, stop: {"Word": 77}[name])
    app, taught = App("cmd2", make_workspace=lambda: _ws(tmp_path, "cmd2")), []
    monkeypatch.setattr(app, "_teach", lambda step, plan, hwnds, seconds, act=False, deny=(): taught.append((hwnds, act)) or "ok")
    try:
        app.handle("plan", {"text": "add page numbers in Word", "mode": "do"})
        assert app.ws.opening == "Word" and app.handle("windows", {})["open"] == "Word"
        assert taught == []
        app.handle("act", {"step": 1, "open": "Word"})
        assert taught == [([77], True)]
    finally:
        app.close()
