"""Direct commands, done as said (D215, D217, owner decisions).

"Open PowerPoint", "close it", "open Notepad and type hello", and as a whole
message the sound, playback, "minimise it", "lock my PC", a search page and the
time: the person's own
words, typed or spoken, are the whole plan, so they are done at once. Nothing
here asks a model, and nothing but the person's own message may be passed in:
a sentence that is not exactly such a command is not one (``parse`` returns
None) and goes the usual way, with a plan the person approves.

What limits it: an app must be in this PC's Start menu list; closing asks the
window to close, so an app still asks about unsaved work; typing goes only
into the text field that has the cursor, never a password field or a command
line, and never presses Enter. When it is not certain which window is meant,
nothing is closed or typed. The input itself is sent by harness/act.py.
"""

from __future__ import annotations

import functools
import re
import time
from dataclasses import dataclass

OPEN_WAIT_S = 15.0  # a cold Office start on this PC's disk
TYPE_WAIT_S = 8.0  # for the opened app to put the cursor somewhere
CLOSE_WAIT_S = 3.0
SETTLE_S = 0.8  # a splash screen is gone by then
RECENT_S = 120.0
#: The window the last open command brought, its app and when: what "it" may mean.
_recent: list = [0, "", 0.0]

_POLITE = re.compile(
    r"^(?:(?:hey bro|orbyn|please|now|just|ok|okay|(?:can|could|would|will) you|"
    r"i (?:want|need) you to|i(?:'d| would) like you to|go ahead and)[\s,]+)+", re.I)  # fmt: skip
_HOW_TO = re.compile(r"^(?:how (?:to|do i|can i)|show me how to)\s+", re.I)
_VERB = re.compile(
    r"^(?P<open>open(?: up)?|launch|start(?: up)?|run|turn on|bring up)\s+(?P<app>.+)$|"
    r"^(?P<close_verb>close|quit|exit)\s+(?P<win>.+)$|"
    r"^(?P<type>type)(?: in| out)?[\s:]+(?P<text>.+)$", re.I | re.S)  # fmt: skip
_NEXT = r"(?=(?:please\s+)?(?:open|launch|start|run|close|quit|exit|type)\s)"
_AND = re.compile(rf"\s*(?:,\s*and then|,\s*then|,\s*and|,|\band then|\bthen|\band)\s+{_NEXT}", re.I)
#: What is typed may itself hold "and close the door": only "then" ends it.
_THEN = re.compile(rf"\s*,?\s*\b(?:and )?then\s+{_NEXT}", re.I)
_THIS = {"it", "this", "that", "this window", "the window", "that window", "this app", "the app", "window"}

_ALIASES = {
    "ppt": "powerpoint", "powerpoint presentation": "powerpoint", "calc": "calculator",
    "vs code": "visual studio code", "vscode": "visual studio code", "code": "visual studio code",
    "explorer": "file explorer", "files": "file explorer", "my files": "file explorer",
    "browser": "microsoft edge", "windows settings": "settings", "ms word": "word", "ms excel": "excel",
}  # fmt: skip
_VENDORS = ("microsoft ", "google ", "adobe ", "windows ", "mozilla ")
_FOLDERS = {
    "downloads": "shell:Downloads", "documents": "shell:Personal", "desktop": "shell:Desktop",
    "pictures": "shell:My Pictures", "music": "shell:My Music", "videos": "shell:My Video",
}  # fmt: skip
_SITES = {
    "youtube": "www.youtube.com", "gmail": "mail.google.com", "google": "www.google.com",
    "google maps": "maps.google.com", "google drive": "drive.google.com", "chatgpt": "chatgpt.com",
    "github": "github.com", "wikipedia": "www.wikipedia.org", "instagram": "www.instagram.com",
    "facebook": "www.facebook.com", "linkedin": "www.linkedin.com", "whatsapp web": "web.whatsapp.com",
}  # fmt: skip
_DOMAIN = re.compile(r"(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|in|io|ai|dev|edu|gov|co|app|uk)", re.I)


@dataclass(frozen=True)
class Command:
    kind: str  # open | close | type, or one that is a whole message (_whole)
    name: str  # as shown: the app, folder or site; "" is the window in front
    target: str = ""  # open: what Windows is asked to open
    text: str = ""  # type: exactly what is typed


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^\w+.# ]", " ", text.replace("\u200b", "").casefold()).split()).strip(" .")


def _forms(name: str) -> set[str]:
    """The ways an app's name is said: with and without its maker's."""

    full = _norm(name)
    short = next((full[len(v) :] for v in _VENDORS if full.startswith(v)), full)
    return {full, short}


def offered(name: str) -> bool:
    """Not an uninstaller, which a near name must never start, nor Orbyn."""

    return not re.search(r"(?i)\buninstall|\bremove\b|^orbyn\b", name)


@functools.lru_cache(maxsize=1)
def installed() -> dict[str, str]:
    """name -> AppID, as in the Start menu. Read once; it takes a second."""

    import pythoncom
    from win32com.shell import shell, shellcon

    pythoncom.CoInitialize()
    desk = shell.SHGetDesktopFolder()
    folder = desk.BindToObject(
        desk.ParseDisplayName(0, None, "shell:AppsFolder")[1], None, shell.IID_IShellFolder
    )
    found = {}
    for item in folder.EnumObjects(0, shellcon.SHCONTF_FOLDERS | shellcon.SHCONTF_NONFOLDERS):
        name = folder.GetDisplayNameOf(item, shellcon.SHGDN_NORMAL)
        if offered(name):
            found[name] = folder.GetDisplayNameOf(
                item, shellcon.SHGDN_FORPARSING | shellcon.SHGDN_INFOLDER
            )
    return found


def warm() -> None:
    try:
        installed()
    except Exception:  # noqa: BLE001 - read again, and said, when it is needed
        pass


def find(said: str, apps: dict[str, str]) -> tuple[str, str] | None:
    """(name, what to open) for what the person called it, or None. Only a
    clear match: the whole name, or a near miss as speech gives ("power
    point"), which never starts an installer."""

    want = re.sub(r"^(?:the|my|a|up)\s+|\s+(?:app|application|program|folder|website|site)$", "", _norm(said))
    want = re.sub(r"\s+(?:please|now|for me)$", "", want)
    want = _ALIASES.get(want, want)
    if not want:
        return None
    for name, app in apps.items():
        if want in _forms(name):
            return name, "shell:AppsFolder\\" + app
    if want in _FOLDERS:
        return want.title(), _FOLDERS[want]
    if want in _SITES or _DOMAIN.fullmatch(want):
        return want if want not in _SITES else want.title(), "https://" + _SITES.get(want, want)
    joined = want.replace(" ", "")
    apps = {n: a for n, a in apps.items() if not re.search(r"(?i)install|setup|update|repair", n)}
    near = [n for n in apps if any(f.replace(" ", "") == joined for f in _forms(n))]
    if not near and len(joined) >= 6:
        from rapidfuzz import fuzz

        near = [n for n in apps if any(fuzz.ratio(f.replace(" ", ""), joined) >= 90 for f in _forms(n))]
    return (near[0], "shell:AppsFolder\\" + apps[near[0]]) if len(near) == 1 else None


_IT = r"(?:it|this|that|(?:this|the|that) window|this app)"
_MUSIC = r"(?:the |this |my )?(?:music|song|video|track|playback)"
_WHOLE = [(re.compile(p, re.I), kind, target) for p, kind, target in (
    (r"(?:set |turn |put |change )?(?:the |my )?(?:volume|sound) (?:up |down )?(?:to|at) (\d{1,3})(?: ?%| percent)?", "sound", "to"),
    (r"(?:(?:turn|put) )?(?:up(?: the| my)? (?:volume|sound)|(?:(?:the|my) )?(?:volume|sound) up|it up)|(?:increase|raise)(?: the| my)? (?:volume|sound)|(?:make it )?louder", "sound", "up"),
    (r"(?:(?:turn|put) )?(?:down(?: the| my)? (?:volume|sound)|(?:(?:the|my) )?(?:volume|sound) down|it down)|(?:decrease|lower|reduce)(?: the| my)? (?:volume|sound)|(?:make it )?quieter", "sound", "down"),
    (r"mute(?: it| (?:the |my )?(?:sound|volume|pc|computer|laptop))?|turn (?:the )?(?:sound|volume) off", "sound", "mute"),
    (r"unmute(?: it| (?:the |my )?(?:sound|volume|pc|computer|laptop))?|turn (?:the )?(?:sound|volume) on", "sound", "unmute"),
    (rf"pause(?: it| {_MUSIC})?|(?:play|resume)(?: {_MUSIC})?|stop {_MUSIC}", "media", "play_pause"),
    (r"(?:next|skip)(?: the| this)?(?: song| track| video)?", "media", "next"),
    (r"(?:previous|last)(?: song| track| video)|previous|go back a (?:song|track)", "media", "previous"),
    (rf"minimi[sz]e(?: {_IT})?", "window", "minimise"),
    (rf"maximi[sz]e(?: {_IT})?|make (?:it|this) (?:full|big)(?: screen)?", "window", "maximise"),
    (r"(?:show|go to)(?: me)?(?: the| my)? desktop|minimi[sz]e (?:everything|all(?: windows)?)", "desktop", ""),
    (r"lock (?:it|(?:the |my |this )?(?:pc|computer|laptop|screen))", "lock", ""),
    (r"what(?:'s| is)(?: the)? time(?: is it)?(?: now)?|what time is it(?: now)?", "tell", "time"),
    (r"what(?:'s| is)(?: the| today's)? (?:date|day)(?: is it)?(?: today)?|what (?:day|date) is it(?: today)?", "tell", "date"),
)]  # fmt: skip
#: A page the person's own words are searched on. "google cloud prices" typed
#: in the chat is a question, so a bare "google ..." is one only by voice.
_SEARCH = re.compile(
    r"^(?:search|look)(?: on| in)? (?P<a>google|youtube) for (?P<qa>.+)$|^search for (?P<qb>.+) (?:on|in) (?P<b>google|youtube)$|"
    r"^(?:play|find|put on) (?P<qc>.+) on (?P<c>youtube)$|^google for (?P<qd>.+)$|^google (?P<said>.+)$", re.I)  # fmt: skip


def _whole(rest: str, bare: bool) -> Command | None:
    """REST when all of it is one of the short commands. ``bare``: it was
    spoken or Do it was pressed, so a lone "next" or "play" is meant."""

    said = re.sub(r"[\s,]+(?:please|now|for me)$", "", rest.strip(" .!?"), flags=re.I)
    for pattern, kind, target in _WHOLE:
        if found := pattern.fullmatch(said):
            if " " not in said and not bare:
                return None
            return Command(kind, said, target, next((g for g in found.groups() if g), "") if target == "to" else "")
    found = _SEARCH.match(said)
    if not found or (found["said"] and not bare):
        return None
    from urllib.parse import quote_plus

    site = (found["a"] or found["b"] or found["c"] or "google").lower()
    words = found["qa"] or found["qb"] or found["qc"] or found["qd"] or found["said"]
    page = "www.youtube.com/results?search_query=" if site == "youtube" else "www.google.com/search?q="
    return Command("page", site.title().replace("Youtube", "YouTube"), "https://" + page + quote_plus(words[:300]), words)


def parse(message: str, *, do_it: bool = False, spoken: bool = False, apps=None) -> tuple[Command, ...] | None:
    """The commands MESSAGE is made of, or None if any part is not one.
    ``do_it``: the person pressed Do it, so "how to open X" asks for it.
    A bare "type ..." is a command only with Do it or by voice: in the chat
    "type 2 diabetes symptoms" is a question."""

    rest = " ".join(message.split()) if "\n" not in message.strip() else ""
    rest = _POLITE.sub("", rest)
    asked = bool(_HOW_TO.match(rest))
    if do_it:
        rest = _POLITE.sub("", _HOW_TO.sub("", rest))
    if rest and len(rest) <= 400 and (one := _whole(rest, do_it or spoken)):
        return (one,)
    if not rest or len(rest) > 2000 or not _VERB.match(rest):
        return None  # most messages end here, before the app list is read
    apps = installed() if apps is None else apps
    out: list[Command] = []
    while rest:
        rest = _POLITE.sub("", rest)
        found = _VERB.match(rest)
        if not found:
            return None
        typing = bool(found["type"])
        tail = found["app"] or found["win"] or found["text"]
        cut = (_THEN if typing else _AND).search(tail)
        said, rest = (tail[: cut.start()], tail[cut.end() :]) if cut else (tail, "")
        said = said.strip()
        if not typing:
            said = said.rstrip(" .!?")
        if typing:
            where = re.search(r"\s+(?:in|into|on)\s+(?:the\s+|my\s+)?([\w .+-]{2,40})$", said.rstrip(" .!?"), re.I)
            app = find(where[1], apps) if where else None
            if app and app[1].startswith("shell:AppsFolder"):
                said = said[: where.start()]
                out.append(Command("open", app[0], app[1], "if closed"))
            # One quotation: "Type 'string' is not assignable to type 'number'" is not.
            quoted = re.fullmatch(r"\"[^\"]+\"|'[^']+'|\u201c[^\u201c\u201d]+\u201d", said)
            if quoted:
                said = said[1:-1]
            opened = any(c.kind == "open" and c.text != "if closed" for c in out)
            if not (quoted or opened or ((do_it or spoken) and not asked and not said.endswith("?"))):
                return None
            if not said.isprintable() or not said:
                return None
            out.append(Command("type", "", "", said))
        elif found["open"]:
            whole = find(said, apps)
            each = [whole] if whole else [find(part, apps) for part in re.split(r"\s*,\s*|\s+and\s+", said)]
            if not all(each):
                return None
            out += [Command("open", *one) for one in each]
        elif _norm(said) in _THIS:
            if found["close_verb"].lower() != "close":
                return None  # "quit it" may mean Orbyn should stop
            out.append(Command("close", ""))
        else:
            app = find(said, apps)
            if not app or not app[1].startswith("shell:AppsFolder"):
                return None  # a tab, a file, a site: not a window of its own
            out.append(Command("close", app[0]))
    return tuple(out) if len(out) <= 6 else None


def named_in(goal: str, apps=None) -> str:
    """The installed app a goal says it is about ("... in Word"), or ""."""

    goal = " " + _norm(goal) + " "
    if not re.search(r" (?:in|on|using|with|open|into|to|from|launch|start|the) ", goal):
        return ""
    apps = installed() if apps is None else apps
    best = ""
    for name in apps:
        for form in _forms(name):
            if len(form) > 3 and len(form) > len(best and _norm(best)) and re.search(
                rf" (?:in|on|using|with|open|into|to|from|launch|start)(?: the| my| microsoft| google| windows)? {re.escape(form)} ", goal
            ):
                best = name
    return best


# --- windows ---------------------------------------------------------------

#: A browser's title is written by the page, so only its program names it.
_BROWSERS = {"chrome.exe": "google chrome", "msedge.exe": "microsoft edge", "firefox.exe": "firefox",
             "brave.exe": "brave", "opera.exe": "opera", "vivaldi.exe": "vivaldi"}  # fmt: skip
#: The desktop and taskbar are windows of Explorer; closing them ends Windows.
_SHELL = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}


def windows() -> list:
    """The windows Orbyn may use, front first; never its own or the desktop."""

    import win32gui

    from ghostcursor.harness.binding import bindable_windows
    from ghostcursor.workspace.app import APP_TITLE

    return [
        w for w in bindable_windows()
        if not w.title.startswith(APP_TITLE) and win32gui.GetClassName(w.hwnd) not in _SHELL
    ]  # fmt: skip


def is_window_of(window, name: str) -> bool:
    """Is it the app's? By its program, or the end of its title, where an app
    writes its own name; what stands before that is a document's."""

    forms, program = _forms(name), window.executable.casefold()
    if program in _BROWSERS:
        return bool(forms & _forms(_BROWSERS[program]))
    last = re.split(r"\s+[-\u2013\u2014]\s+", window.title)[-1]
    return bool(forms & _forms(last)) or _norm(program.removesuffix(".exe")) in forms


def app_name(window) -> str:
    """The app only: a title can name a document or a person (rule 6)."""

    try:
        known = next((n for n in installed() if is_window_of(window, n)), "")
    except Exception:  # noqa: BLE001 - the name is only for the reply
        known = ""
    return known or window.executable.removesuffix(".exe")


def _order() -> list[tuple[int, str, bool]]:
    """(window, title, not pinned on top) of each window not minimised, front
    first; protected windows too, so that none is silently passed over."""

    import win32gui

    from ghostcursor.harness.binding import _visible_top_level

    return [
        (h, title, not win32gui.GetWindowLong(h, -20) & 8)  # WS_EX_TOPMOST
        for h, title in _visible_top_level() if not win32gui.IsIconic(h)
    ]


def current():
    """The window "it" means: the one in front or, with Orbyn itself in front,
    the one behind it. ValueError when Orbyn may not use that window."""

    from ghostcursor.harness import act
    from ghostcursor.workspace.app import APP_TITLE

    order, at, usable = _order(), act.front_window(), windows()
    if any(h == at and title == APP_TITLE for h, title, _ in order) or act.is_own(at):
        # A pinned window is not "the one behind", unless Orbyn may not use it:
        # the person may well mean that one, so it is refused, not passed over.
        ours = {w.hwnd for w in usable}
        at = next((h for h, title, plain in order
                   if (plain or h not in ours) and title != APP_TITLE and not act.is_own(h)), 0)  # fmt: skip
    found = next((w for w in usable if w.hwnd == at), None)
    if found is None:
        raise ValueError("Click the window you mean first: the one in front is not one Orbyn may use.")
    return found


def meant():
    """``current()``, but refused just after an open whose window is not the
    one in front: "it" could be either, and closing the wrong one loses work."""

    window = current()
    hwnd, name, when = _recent
    if window.hwnd != hwnd and time.monotonic() - when < RECENT_S and any(w.hwnd == hwnd for w in windows()):
        raise ValueError(f"{name} was opened last, but another window is in front: say the app's name.")
    return window


class Stopped(Exception):
    """The person stopped it."""


def _wait(until, seconds, stop, clock=time.monotonic, pause=time.sleep):
    end = clock() + seconds
    while True:
        if stop():
            raise Stopped
        found = until()
        if found or clock() >= end:
            return found
        pause(0.1)


def open_app(name: str, target: str, *, stop, certain: bool = True) -> int:
    """Open it and return its window, or 0. ``certain``: only a window that is
    clearly this app's and stays (a splash screen goes), since the next
    command closes it or types there; else any new window shows it opened."""

    from ghostcursor.harness import act

    before, was = {w.hwnd for w in windows()}, act.front_window()
    if stop():
        raise Stopped
    act.open_target(target)
    seen: dict[int, float] = {}
    began = time.monotonic()

    def came():
        now, at = windows(), act.front_window()
        fresh = [w for w in now if w.hwnd not in before or (w.hwnd == at and at != was)]
        if not certain:  # its own window if it can be told, else whatever came
            named = [w.hwnd for w in fresh if is_window_of(w, name)]
            return named[0] if named else fresh[0].hwnd if fresh and time.monotonic() - began > 3 * SETTLE_S else 0
        # An app that keeps one window only brings it forward, or had it there.
        mine = [w.hwnd for w in fresh + [w for w in now if w.hwnd == at] if is_window_of(w, name)]
        for hwnd in list(seen):
            if hwnd not in mine:
                del seen[hwnd]
        for hwnd in mine:
            # One that was there already: wait longer, a new one may be coming.
            settled = SETTLE_S if hwnd not in before else 4 * SETTLE_S
            if time.monotonic() - seen.setdefault(hwnd, time.monotonic()) >= settled:
                return hwnd
        return 0

    return _wait(came, OPEN_WAIT_S, stop) or 0


def window_for(name: str, *, stop) -> int:
    """The app's window, opened if it has none (what a plan starts in)."""

    apps = installed()
    if name not in apps:
        raise ValueError(f"{name} is not installed here")
    here = next((w.hwnd for w in windows() if is_window_of(w, name)), 0)
    hwnd = here or open_app(name, "shell:AppsFolder\\" + apps[name], stop=stop)
    if not hwnd:
        raise ValueError(f"{name} did not show a window. Open it, then try again.")
    return hwnd


def _type(text: str, hwnd: int, stop) -> str:
    from ghostcursor import dictation
    from ghostcursor.harness import act

    last = "nothing typed: no text field has the cursor there"
    if stop():
        raise Stopped
    fetched = False

    def once():
        nonlocal last, fetched
        if act.front_window() != hwnd and not fetched:
            fetched = True  # once: a person who then goes elsewhere is not pulled back
            act.bring_forward(hwnd)
            time.sleep(0.15)  # let the app put its cursor back
        last = dictation.type_into(
            text, before=0, escape=stop, say=lambda _line: None, wait_s=0,
            foreground=lambda: hwnd if act.front_window() == hwnd else 0,
        )  # fmt: skip
        # Tried again only while nothing was sent and the app is still opening.
        return "no text field" not in last and "no other window" not in last and "too slowly" not in last

    _wait(once, TYPE_WAIT_S, stop)
    if "no text field" in last or "no other window" in last:
        raise ValueError("Click where the words should go, then say it again: no text box has the cursor.")
    if last.startswith(("nothing typed", "cancelled")):
        raise ValueError(last[0].upper() + last[1:] + ".")
    return f"Typed \u201c{text}\u201d."


def _do(command: Command, say) -> str:
    """One of the short commands (``_whole``)."""

    from ghostcursor.harness import act

    kind, target = command.kind, command.target
    if kind == "sound":
        from ghostcursor import sound

        act.may_act()
        how = {"up": {"by": 10}, "down": {"by": -10}, "mute": {"mute": True}, "unmute": {"mute": False}}
        return sound.change(**(how.get(target) or {"to": int(command.text)}))
    if kind == "media":
        act.media_key(target)
        return {"play_pause": "Done: play or pause.", "next": "Skipped to the next one.", "previous": "Went back one."}[target]
    if kind == "window":
        window = meant()
        act.resize_window(window.hwnd, target)
        return f"{'Minimised' if target == 'minimise' else 'Maximised'} {app_name(window)}."
    if kind == "desktop":
        act.show_desktop()
        return "Here is your desktop."
    if kind == "lock":
        act.lock_pc()
        return "Locked."
    if kind == "page":
        from ghostcursor import policy

        if policy.max_egress() <= policy.LOCAL:  # the words themselves would leave
            raise PermissionError(f"Not searched: {policy.why_offline('searching the web')}.")
        say(f"Opening {command.name}")
        act.open_target(target)
        return f"Searched {command.name} for \u201c{command.text}\u201d."
    now = time.localtime()
    return f"It is {time.strftime('%I:%M %p', now).lstrip('0')}." if target == "time" else f"It is {time.strftime('%A', now)}, {now.tm_mday} {time.strftime('%B %Y', now)}."


def run(commands, *, stop, say=lambda _line: None) -> str:
    """Do them in order; the first that fails ends it, and is said."""

    import pythoncom

    from ghostcursor.harness import act

    pythoncom.CoInitialize()  # text fields are read through UI Automation here
    done, at = [], 0
    try:
        for number, command in enumerate(commands, start=1):
            if stop():
                raise Stopped
            if command.kind == "open":
                say(f"Opening {command.name}")
                here = command.text and next((w.hwnd for w in windows() if is_window_of(w, command.name)), 0)
                last = number == len(commands) or commands[number].kind == "open"
                at = here or open_app(command.name, command.target, stop=stop, certain=not last)
                if any(w.hwnd == at and is_window_of(w, command.name) for w in windows()):
                    _recent[:] = [at, command.name, time.monotonic()]
                if not here:
                    done.append(f"Opened {command.name}." if at else f"Asked Windows to open {command.name}.")
                if not at and not last:
                    raise ValueError("Its window did not come up in time, so Orbyn did nothing more.")
            elif command.kind == "close":
                say(f"Closing {command.name or 'the window'}")
                if command.name:
                    mine = [w for w in windows() if is_window_of(w, command.name)]
                    if not mine:
                        raise ValueError(f"{command.name} is not open.")
                elif at:
                    mine = [w for w in windows() if w.hwnd == at]
                    if not mine:
                        raise ValueError("That window is already gone.")
                else:
                    mine = [meant()]
                window, more = mine[0], len(mine) - 1
                name = command.name or app_name(window)
                act.close_window(window.hwnd)
                gone = _wait(lambda h=window.hwnd: h not in {w.hwnd for w in windows()}, CLOSE_WAIT_S, stop)
                done.append(
                    f"Closed {name}." + (f" {more} more of its windows are open: say it again to close the next." if more else "")
                    if gone else f"{name} is still open: it may be asking about unsaved work. Answer it there."
                )  # fmt: skip
                at = 0
            elif command.kind != "type":
                done.append(_do(command, say))
            else:
                say("Typing")
                done.append(_type(command.text, at or meant().hwnd, stop))
    except Stopped:
        done.append("Stopped.")
    except (ValueError, PermissionError, OSError) as exc:
        done.append(str(exc) or "That did not work.")
    return " ".join(done)


def explain(commands) -> str:
    """Show me, for the same words: how the person does it themselves."""

    how = []
    for command in commands:
        if command.kind == "open" and command.target.startswith("shell:AppsFolder"):
            how.append(f"To open {command.name}: press the Windows key, type \u201c{command.name}\u201d, then press Enter.")
        elif command.kind == "open":
            how.append(f"To open {command.name}: use File Explorer or your browser.")
        elif command.kind == "close":
            how.append(f"To close {command.name or 'the window'}: press the X at its top right, or Alt+F4.")
        elif command.kind != "type":
            how.append("That is one Orbyn can do for you.")
        else:
            how.append(f"Click where the words should go, then type \u201c{command.text}\u201d.")
    return " ".join(how) + " Or press Do it and Orbyn does it."
