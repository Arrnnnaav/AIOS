"""Act on the web in the background (D202): one goal the person approved,
worked toward in Orbyn's OWN hidden browser while they keep using their PC.

The browser is headless with a throwaway profile (harness/browser.py), so
input goes to the page through CDP, never to the system mouse or keyboard.
The drive clicks only, Jev choosing each observed control (D185); risky
labels and the deny list are refused at click time. Stop, ESC, the time
limit and the step cap each end it, and the browser closes on every exit.
Only the person starts it, approving this one task: never a routine, an
agent, a plan or a chat "yes".
"""

from __future__ import annotations

import time

#: Default and hard limits for one background task (D202).
DEFAULT_SECONDS = 180.0
DEFAULT_STEPS = 8
MAX_STEPS = 20


def _escape_pressed() -> bool:  # pragma: no cover - reads the real keyboard
    import win32api
    import win32con

    return bool(win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8001)


def web_task(
    goal: str,
    url: str,
    *,
    gateway,
    approved: bool,
    deny=(),
    max_steps: int = DEFAULT_STEPS,
    seconds: float = DEFAULT_SECONDS,
    stop=lambda: False,
    escape=None,
    clock=time.monotonic,
    launch=None,
):
    """Work toward ``goal`` starting at ``url`` in a hidden browser; returns
    the drive's Result. Refuses, before anything launches, unless the person
    approved this task, the start is an http(s) page, the step cap is within
    MAX_STEPS and the organisation allows Orbyn to act."""

    from ghostcursor import audit, policy

    goal = " ".join((goal or "").split())
    if not goal or len(goal) > 500:
        raise ValueError("say what to do on the page in under 500 characters")
    url = (url or "").strip()
    if not url.lower().startswith(("https://", "http://")):
        raise ValueError("start from a web page (an http or https address)")
    if not 1 <= max_steps <= MAX_STEPS:
        raise ValueError(f"a background task takes 1 to {MAX_STEPS} steps")
    if policy.act_disabled():  # D187: before a browser even starts
        raise PermissionError("your organisation allows Orbyn to guide, not act")
    if not policy.allows("web"):  # offline switch, MaxEgress, AllowedProviders
        raise PermissionError(policy.why_offline("opening web pages"))
    if not approved:
        raise PermissionError("a background task needs your approval first")
    if launch is None:
        from ghostcursor.harness.browser import Browser

        launch = Browser.launch
    escape = escape or _escape_pressed
    deadline = clock() + seconds

    def stopped() -> bool:
        return bool(stop() or escape() or clock() >= deadline)

    audit.record("drive_approved", max_steps=max_steps)
    # A blank page first: the address itself may be a download, and those are
    # blocked only once the browser has been told so.
    owned = launch("about:blank", background=True)
    try:
        page = owned.page()
        try:
            # Nothing the drive clicks may save a file behind the person's back.
            # Browser-wide, so a popup or a new tab a click opens is covered too.
            page.cmd("Browser.setDownloadBehavior", {"behavior": "deny"})
            page.navigate(url)
            return page.drive(
                goal,
                gateway,
                approved=True,
                deny=tuple(deny),
                max_steps=max_steps,
                stop=stopped,
            )
        finally:
            page.close()
    finally:
        owned.close()  # the process tree and its profile, on every exit


def describe(goal: str, url: str, max_steps: int = DEFAULT_STEPS, seconds: float = DEFAULT_SECONDS) -> str:
    """What the person approves, in plain words, right before it starts."""

    return (
        f"Orbyn will work in its own hidden browser, starting at {url}, toward: "
        f"{' '.join(goal.split())}\n"
        f"It only clicks (never types), at most {max_steps} times; it will not "
        "click anything that deletes, sends, pays, signs in or similar. It starts "
        "with a fresh browser profile and none of your saved logins, and saves no "
        "downloads. It stops on Stop, ESC anywhere, or after "
        f"{seconds / 60:g} minutes, and the browser is deleted when it ends."
    )


#: How each drive outcome reads to the person.
_OUTCOMES = {
    "done": "done",
    "handed_back": "it needs you for the next step",
    "blocked": "stopped before a step it may not do",
    "busy": "stopped: busy",
    "max_steps": "used all its steps without finishing",
    "not_approved": "not approved",
    "stopped": "stopped",
    "needs_confirm": "it needs you for the next step",
}


def summary(result) -> str:
    said = _OUTCOMES.get(result.status, result.status)
    why = f" ({result.reason})" if result.reason else ""
    clicks = "1 click" if result.steps == 1 else f"{result.steps} clicks"
    return f"{said} after {clicks}{why}"
