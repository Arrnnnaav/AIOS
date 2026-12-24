"""D202: Act on the web in the background, in Orbyn's own hidden browser.

Properties: nothing launches without the person's approval of this one task;
only an http(s) start page; the browser is headless with a throwaway profile
and is closed on every exit; Stop, ESC, the time limit and the step cap end
it; the organisation's act policy is honoured before anything starts; each
click is recorded locally without page text."""

from __future__ import annotations

import pytest

from ghostcursor.harness import background, browser


class FakePage:
    def __init__(self, log, drive_result="done", raises=None, on_drive=None):
        self.log, self.drive_result, self.raises, self.on_drive = log, drive_result, raises, on_drive

    def navigate(self, url, **kw):
        self.log.append(("navigate", url))

    def cmd(self, method, params=None):
        self.log.append((method, params))
        return {}

    def drive(self, goal, gateway, *, approved, deny, max_steps, stop):
        self.log.append(("drive", goal, approved, tuple(deny), max_steps))
        self.stop = stop
        if self.on_drive:
            self.on_drive(stop)
        if self.raises:
            raise self.raises
        return self.drive_result

    def close(self):
        self.log.append(("page_close",))


class FakeBrowser:
    def __init__(self, log, page):
        self.log, self._page = log, page

    def page(self):
        return self._page

    def close(self):
        self.log.append(("browser_close",))


def _launcher(log, **page_kw):
    def launch(url="about:blank", *, background=False):
        log.append(("launch", url, background))
        return FakeBrowser(log, FakePage(log, **page_kw))

    return launch


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    from ghostcursor import audit, policy

    monkeypatch.setattr(policy, "act_disabled", lambda: False)
    recorded = []
    monkeypatch.setattr(audit, "record", lambda event, **f: recorded.append((event, f)) or True)
    return recorded


def _run(log, **kw):
    args = dict(
        gateway=object(),
        approved=True,
        launch=_launcher(log),
        escape=lambda: False,
    )
    args.update(kw)
    return background.web_task("find the opening hours", "https://example.org", **args)


def test_nothing_launches_without_approval_of_this_task():
    log = []
    with pytest.raises(PermissionError):
        _run(log, approved=False)
    assert log == []


@pytest.mark.parametrize(
    "url", ["file:///C:/secret.txt", "javascript:alert(1)", "chrome://settings", "", "example.org"]
)
def test_only_a_web_page_can_be_the_start(url):
    log = []
    with pytest.raises(ValueError):
        background.web_task("g", url, gateway=object(), approved=True, launch=_launcher(log))
    assert log == []


def test_an_organisation_that_allows_guidance_only_stops_it_before_launch(monkeypatch):
    from ghostcursor import policy

    monkeypatch.setattr(policy, "act_disabled", lambda: True)
    log = []
    with pytest.raises(PermissionError):
        _run(log)
    assert log == []


def test_it_runs_headless_drives_once_with_the_gate_and_always_closes(_quiet):
    log = []
    assert _run(log, deny=("unsubscribe",), max_steps=5) == "done"
    assert log[0] == ("launch", "about:blank", True)  # hidden, own browser
    assert log.index(("navigate", "https://example.org")) > 1  # once downloads are off
    assert ("drive", "find the opening hours", True, ("unsubscribe",), 5) in log
    assert log[-2:] == [("page_close",), ("browser_close",)]
    assert ("drive_approved", {"max_steps": 5}) in _quiet


def test_the_browser_closes_even_when_the_drive_fails():
    log = []
    with pytest.raises(RuntimeError):
        _run(log, launch=_launcher(log, raises=RuntimeError("page crashed")))
    assert log[-1] == ("browser_close",)


@pytest.mark.parametrize("which", ["stop", "escape", "deadline"])
def test_stop_esc_and_the_time_limit_each_end_it(which):
    log, seen = [], {}
    now = [100.0]

    def on_drive(stop):
        seen["before"] = stop()
        if which == "deadline":
            now[0] = 100.0 + 61
        flags[which] = True
        seen["after"] = stop()

    flags = {"stop": False, "escape": False}
    _run(
        log,
        seconds=60,
        stop=lambda: flags["stop"],
        escape=lambda: flags["escape"],
        clock=lambda: now[0],
        launch=_launcher(log, on_drive=on_drive),
    )
    assert seen == {"before": False, "after": True}


def test_the_step_cap_is_bounded():
    log = []
    with pytest.raises(ValueError):
        _run(log, max_steps=50)
    assert log == []


def test_launch_background_is_headless_with_a_throwaway_profile(monkeypatch, tmp_path):
    seen = {}

    class Proc:
        pid = 1

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    (tmp_path / "chrome.exe").touch()  # hermetic: never this PC's own Chrome
    monkeypatch.setattr(browser, "_CHROME", tmp_path / "chrome.exe")
    monkeypatch.setattr(browser, "find_browser", lambda: tmp_path / "chrome.exe")
    monkeypatch.setattr(browser.subprocess, "Popen", lambda args, **kw: seen.setdefault("args", args) and Proc())
    monkeypatch.setattr(browser._DIRECT, "open", lambda *a, **k: None)
    made = browser.Browser.launch("https://example.org", background=True)
    made.close()
    args = seen["args"]
    assert "--headless=new" in args
    assert any(a.startswith("--user-data-dir=") and "orbyn-cdp-" in a for a in args)
    visible = []
    monkeypatch.setattr(browser.subprocess, "Popen", lambda args, **kw: visible.append(args) or Proc())
    browser.Browser.launch("https://example.org").close()
    assert "--headless=new" not in visible[0]  # /web keeps its visible window


def test_each_page_click_is_recorded_locally_without_page_text(monkeypatch, _quiet):
    page = browser.Page.__new__(browser.Page)
    page.executable = "chrome.exe"
    calls = []
    page.cmd = lambda method, params=None: calls.append(method) or {}
    monkeypatch.setattr(page, "_rect", lambda node: (0, 0, 10, 10), raising=False)
    monkeypatch.setattr(page, "_hit_is", lambda node, x, y: True, raising=False)
    from ghostcursor.harness import binding

    monkeypatch.setattr(binding, "denied", lambda exe: False)
    control = browser.PageControl("button", "Opening hours", 7, (0, 0, 10, 10))
    page.click(control, approved=True)
    assert "Input.dispatchMouseEvent" in calls
    events = [f for e, f in _quiet if e == "act_step"]
    assert events == [{"via": "browser", "action": "click", "control_type": "button", "app": "chrome.exe", "outcome": "done"}]


def test_the_approval_text_names_the_page_the_goal_and_the_limits():
    text = background.describe("find the  opening hours", "https://example.org", 5, 120)
    for part in ("hidden browser", "https://example.org", "find the opening hours", "never types", "at most 5", "2 minutes", "ESC"):
        assert part in text


def test_a_result_reads_in_plain_words():
    from ghostcursor.harness.drive import Result

    assert background.summary(Result("done", steps=3)) == "done after 3 clicks"
    assert background.summary(Result("blocked", "'Delete' is risky", 1)) == (
        "stopped before a step it may not do after 1 click ('Delete' is risky)"
    )


def _clickable_page(monkeypatch, calls):
    page = browser.Page.__new__(browser.Page)
    page.executable = "chrome.exe"
    page.cmd = lambda method, params=None: calls.append(method) or {}
    monkeypatch.setattr(page, "_rect", lambda node: (0, 0, 10, 10), raising=False)
    monkeypatch.setattr(page, "_hit_is", lambda node, x, y: True, raising=False)
    from ghostcursor.harness import binding

    monkeypatch.setattr(binding, "denied", lambda exe: False)
    return page


def test_a_stop_during_the_checks_before_a_click_stops_the_click(monkeypatch):
    """Review of 0309a6b: the drive's stop() is read before act(), but the
    click's checks take several CDP round trips; it is read again last."""

    calls = []
    page = _clickable_page(monkeypatch, calls)
    control = browser.PageControl("button", "Opening hours", 7, (0, 0, 10, 10))
    with pytest.raises(PermissionError):
        page.click(control, approved=True, stop=lambda: True)
    assert "Input.dispatchMouseEvent" not in calls
    page.click(control, approved=True, stop=lambda: False)
    assert "Input.dispatchMouseEvent" in calls


def test_the_drive_hands_its_stop_to_each_click(monkeypatch):
    calls, seen = [], {}
    page = _clickable_page(monkeypatch, calls)
    control = browser.PageControl("button", "Opening hours", 7, (0, 0, 10, 10))
    monkeypatch.setattr(page, "controls", lambda: [control], raising=False)
    monkeypatch.setattr(page, "visible_text_now", lambda node: "Opening hours", raising=False)
    monkeypatch.setattr(page, "label_now", lambda node: "Opening hours", raising=False)
    monkeypatch.setattr(page, "click", lambda c, **k: seen.update(k), raising=False)

    class Gate:
        def choose(self, envelope, ids, **kw):
            from ghostcursor.providers.schemas import Choice

            return Choice(ids[0], {ids[0]: 1.0}) if "stop" not in seen else Choice("DONE", {"DONE": 1.0})

    halt = lambda: False  # noqa: E731
    page.drive("g", Gate(), approved=True, max_steps=2, stop=halt)
    assert seen["stop"] is halt


def test_a_cdp_reply_that_never_comes_ends_at_the_deadline():
    page = browser.Page.__new__(browser.Page)
    page._id, page.timeout_s = 0, 0.05

    class Chatty:  # events keep arriving, the reply never does
        sent = 0

        def send(self, raw):
            pass

        def recv(self):
            import time

            self.sent += 1
            assert self.sent < 2000, "cmd kept waiting past its deadline"  # fail, never hang
            time.sleep(0.001)
            return '{"method": "Network.dataReceived"}'

    page.ws = Chatty()
    with pytest.raises(RuntimeError):
        page.cmd("DOM.getDocument")


def test_background_mode_denies_downloads_and_windows_sign_in(monkeypatch, tmp_path):
    seen = {}

    class Proc:
        pid = 1

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    (tmp_path / "chrome.exe").touch()  # hermetic: never this PC's own Chrome
    monkeypatch.setattr(browser, "_CHROME", tmp_path / "chrome.exe")
    monkeypatch.setattr(browser, "find_browser", lambda: tmp_path / "chrome.exe")
    monkeypatch.setattr(browser.subprocess, "Popen", lambda args, **kw: seen.setdefault("args", args) and Proc())
    monkeypatch.setattr(browser._DIRECT, "open", lambda *a, **k: None)
    browser.Browser.launch("https://example.org", background=True).close()
    assert "--auth-server-allowlist=_" in seen["args"]  # no NTLM/Kerberos to any site
    log = []
    page = FakePage(log)
    page.cmd = lambda method, params=None: log.append((method, params))
    _run(log, launch=lambda url, background: FakeBrowser(log, page))
    deny = ("Browser.setDownloadBehavior", {"behavior": "deny"})  # every tab, popups too
    assert deny in log and log.index(deny) < [e[0] for e in log].index("drive")


def test_the_approval_text_is_honest_about_logins_and_esc():
    text = background.describe("g", "https://example.org")
    assert "not signed in" not in text
    assert "none of your saved logins" in text and "ESC anywhere" in text


def test_stop_also_cancels_a_pending_model_choice(monkeypatch):
    """Review of 4471644: Stop reaches the model call itself, not only the
    next click."""

    calls = []
    page = _clickable_page(monkeypatch, calls)
    control = browser.PageControl("button", "Opening hours", 7, (0, 0, 10, 10))
    monkeypatch.setattr(page, "controls", lambda: [control], raising=False)
    seen = {}

    class Gate:
        def choose(self, envelope, ids, **kw):
            from ghostcursor.providers.schemas import Choice

            seen["cancelled"] = kw.get("cancelled")
            return Choice("DONE", {"DONE": 1.0})

    halt = lambda: False  # noqa: E731
    page.drive("g", Gate(), approved=True, max_steps=2, stop=halt)
    assert seen["cancelled"] is halt


def test_the_model_sees_opaque_ids_never_the_browsers_node_handles(monkeypatch):
    """FOLLOWUPS (D202 review): option ids are per-look labels; the CDP
    backendNodeId stays on this computer and still names the click."""

    calls, seen, clicked = [], {}, []
    page = _clickable_page(monkeypatch, calls)
    controls = [
        browser.PageControl("button", "Opening hours", 731, (0, 0, 10, 10)),
        browser.PageControl("link", "Contact", 912, (0, 20, 10, 30)),
    ]
    monkeypatch.setattr(page, "controls", lambda: controls, raising=False)
    monkeypatch.setattr(page, "visible_text_now", lambda node: "x", raising=False)
    monkeypatch.setattr(page, "label_now", lambda node: {731: "Opening hours", 912: "Contact"}[node], raising=False)
    monkeypatch.setattr(page, "click", lambda c, **k: clicked.append(c.backend_node_id), raising=False)

    class Gate:
        def choose(self, envelope, ids, **kw):
            from ghostcursor.providers.schemas import Choice

            seen.setdefault("ids", ids)
            seen.setdefault("tainted", set(envelope.tainted))
            pick = "DONE" if clicked else ids[1]
            return Choice(pick, {pick: 1.0})

    page.drive("g", Gate(), approved=True, max_steps=3)
    assert not {"731", "912"} & set(seen["ids"]) and not {"731", "912"} & seen["tainted"]
    assert clicked == [912]  # the second offered id still clicks the right node


def test_background_mode_never_uses_edge(monkeypatch, tmp_path):
    """FOLLOWUPS (D202 review): a fresh Edge profile may sign in to the
    Windows Microsoft account on its own, and only machine-wide policy turns
    that off. A hidden task therefore runs only in Chrome; Edge-only PCs get
    a plain refusal. The visible /web reader may still use Edge."""

    launched = []
    monkeypatch.setattr(browser, "_CHROME", tmp_path / "no-chrome.exe")  # not installed
    monkeypatch.setattr(browser, "find_browser", lambda: tmp_path / "msedge.exe")
    monkeypatch.setattr(browser.subprocess, "Popen", lambda args, **kw: launched.append(args))
    with pytest.raises(RuntimeError, match="Chrome"):
        browser.Browser.launch("https://example.org", background=True)
    assert launched == []
