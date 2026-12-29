"""Act on any application (D182): perform one plan step on the control the
harness observed and Jev chose.

The ONLY module allowed to synthesize input (tests/test_no_input_synthesis.py).
Input lands only at the centre of an observed control's current rectangle --
never at a position a model supplied. The session asks the user to approve the
plan first and to confirm risky controls; ESC stops the loop between steps.
"""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.OpenInputDesktop.restype = wintypes.HANDLE
_user32.GetUserObjectInformationW.argtypes = (
    wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p
)  # fmt: skip
_user32.CloseDesktop.argtypes = (wintypes.HANDLE,)
_user32.WindowFromPoint.restype = wintypes.HWND
_user32.WindowFromPoint.argtypes = (wintypes.POINT,)
_user32.GetAncestor.restype = wintypes.HWND
_user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
_user32.GetWindowThreadProcessId.argtypes = (
    wintypes.HWND,
    ctypes.POINTER(wintypes.DWORD),
)
_user32.GetWindow.restype = wintypes.HWND
_user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
_user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)

_INPUT_MOUSE, _INPUT_KEYBOARD = 0, 1
#: Stamped in dwExtraInfo of every event Orbyn sends ("ORBN"), so a hook or an
#: audit can tell Orbyn's input from the user's (Aside stamps "SUCE" the same
#: way and skips it in its low-level hooks).
INPUT_SIGNATURE = 0x4E42524F
#: Before acting, Orbyn waits for the user to let go of any key or mouse
#: button (Aside's check, minus its hook). A whole perform() -- this wait, the
#: 0.15 s focus pause and paste_text's two clipboard opens (0.1 s each at
#: worst) -- stays under D020's 0.5 s; a longer hold retries on the next tick.
#: paste_text's restore wait (PASTE_SETTLE_S) and restore run after perform() returns.
MAX_HELD_WAIT_S = 0.1
_VK_ESCAPE = 0x1B
#: Browser, volume, media and launch-app keys (VK_BROWSER_BACK to
#: VK_LAUNCH_APP2). They change no click or typed letter, and a keyboard may
#: report one held for good (0xB7 on this PC, live 10 Dec), which made Act
#: refuse forever.
_MEDIA_KEYS = range(0xA6, 0xB8)
_KEYUP, _UNICODE = 0x0002, 0x0004
#: Page keys, End, Home, the arrows, Insert and Delete: without this flag they
#: are the number pad's, and with NumLock on Shift+arrow selects nothing.
_EXTENDED, _EXTENDED_KEYS = 0x0001, frozenset({*range(0x21, 0x29), 0x2D, 0x2E})
_MOVE, _LEFTDOWN, _LEFTUP = 0x0001, 0x0002, 0x0004
_RIGHTDOWN, _RIGHTUP = 0x0008, 0x0010
_ABSOLUTE, _VIRTUALDESK = 0x8000, 0x4000
_ULONG_PTR = ctypes.c_size_t

#: Named keys for "keys" steps; letters, digits and f1-f12 are computed.
_VK = {
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
    "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27,
}  # fmt: skip


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]


#: How many times this process pressed or typed anything: tells a step that
#: was refused before any input from one that may have changed something.
_sent = 0


def inputs_sent() -> int:
    return _sent


def _count_input() -> None:
    global _sent
    _sent += 1


def _send(events: list[_INPUT]) -> None:
    if not events:
        return
    _count_input()  # first: a partial send counts too
    array = (_INPUT * len(events))(*events)
    sent = _user32.SendInput(len(events), array, ctypes.sizeof(_INPUT))
    if sent != len(events):
        raise OSError(f"SendInput delivered {sent} of {len(events)} events")


def _key(vk: int = 0, *, up: bool = False, char: str = "") -> _INPUT:
    flags = (_KEYUP if up else 0) | (_UNICODE if char else 0)
    if vk in _EXTENDED_KEYS:
        flags |= _EXTENDED
    event = _INPUT(type=_INPUT_KEYBOARD)
    event.u.ki = _KEYBDINPUT(vk, ord(char) if char else 0, flags, 0, INPUT_SIGNATURE)
    return event


def vk_of(name: str) -> int:
    name = name.strip().casefold()
    if name in _VK:
        return _VK[name]
    if len(name) == 1 and name.isascii() and name.isalnum():  # not media keys
        return ord(name.upper())
    if name.startswith("f") and name[1:].isdigit() and 1 <= int(name[1:]) <= 12:
        return 0x70 + int(name[1:]) - 1
    raise ValueError(f"unknown key {name!r}")


def chord_events(chord: str) -> list[_INPUT]:
    """``ctrl+shift+s`` -> modifiers down, key down/up, modifiers up. ESC is
    refused: it is the user's stop key, not the model's. The Windows key and
    Alt+Tab are refused too: they reach the shell or another app, outside the
    window the user approved (Aside's computer-use helper refuses them too)."""

    # An empty part ("ctrl++") reaches vk_of and is refused, not dropped:
    # dropping it would send a different chord from the one the plan showed.
    names = ["".join(n.split()).casefold() for n in chord.split("+")]  # "page down"
    if {"esc", "escape"} & set(names):
        raise ValueError(f"refused key chord {chord!r}")
    vks = [vk_of(n) for n in names]
    # Judged on the key codes, so no spelling of a name slips past.
    if {0x1B, 0x5B, 0x5C} & set(vks) or {0x12, 0x09} <= set(vks):
        raise ValueError(f"refused key chord {chord!r}")
    return [_key(v) for v in vks] + [_key(v, up=True) for v in reversed(vks)]


def text_events(text: str) -> list[_INPUT]:
    events = []
    for char in text.replace("\r\n", "\n"):
        if char == "\n":
            events += [_key(0x0D), _key(0x0D, up=True)]
        else:  # wScan is 16 bits: an emoji goes as its surrogate pair
            units = char.encode("utf-16-le")
            for unit in (units[i : i + 2] for i in range(0, len(units), 2)):
                code = chr(int.from_bytes(unit, "little"))
                events += [_key(char=code), _key(char=code, up=True)]
    return events


def _open_clipboard(c, tries: int = 5):
    """OpenClipboard, retrying briefly: another process may hold it for a
    moment. Raises OSError if it stays locked."""

    for _ in range(tries):
        try:
            c.OpenClipboard()
            return
        except Exception:
            time.sleep(0.02)
    raise OSError("the clipboard is held by another program")


def get_clipboard_text() -> str | None:
    """The clipboard's text, or None if it is empty. Read ONLY so the
    user's prior clipboard can be put back after a paste; the value stays on
    this machine -- it is never sent to a model, stored or logged. A picture
    or copied files cannot be put back as text, so paste_text is refused
    then instead of emptying the user's clipboard."""

    import win32clipboard as c

    _open_clipboard(c)
    try:
        if c.IsClipboardFormatAvailable(c.CF_UNICODETEXT):
            # Text beside a picture or files: the restore puts back text only,
            # so the picture would be lost. Refuse that case as for a picture.
            # PNG is a registered format (browsers copy images as it); HTML
            # and RTF are not counted: only formatting is lost with them.
            png = c.RegisterClipboardFormat("PNG")
            if any(c.IsClipboardFormatAvailable(f) for f in (*_NON_TEXT_FORMATS, png)):
                raise PermissionError(
                    "the clipboard holds a picture or files, so Orbyn did not paste over it"
                )
            return c.GetClipboardData(c.CF_UNICODETEXT)
        if c.CountClipboardFormats():
            raise PermissionError(
                "the clipboard holds a picture or files, so Orbyn did not paste over it"
            )
        return None
    finally:
        c.CloseClipboard()


#: CF_BITMAP, CF_METAFILEPICT, CF_TIFF, CF_DIB, CF_ENHMETAFILE, CF_HDROP,
#: CF_DIBV5: what a text-only restore cannot put back.
_NON_TEXT_FORMATS = (2, 3, 6, 8, 14, 15, 17)


#: Registered formats that keep a clipboard entry out of Windows clipboard
#: history, cloud clipboard sync and clipboard monitors: what Orbyn puts there
#: is plan text on its way into one field, not something to keep or upload.
_PRIVATE_FORMATS = (
    ("ExcludeClipboardContentFromMonitorProcessing", b"\x00\x00\x00\x00"),
    ("CanIncludeInClipboardHistory", b"\x00\x00\x00\x00"),
    ("CanUploadToCloudClipboard", b"\x00\x00\x00\x00"),
)


def set_clipboard_text(text: str | None) -> None:
    """Put ``text`` on the clipboard, or clear it when ``text`` is falsy. Used
    to carry known text into an app and to restore the prior clipboard after;
    Orbyn's text is never left behind (restore clears it when the prior
    clipboard was empty or non-text). Neither write enters clipboard history
    or cloud sync: Orbyn's text is not the user's, and the user's restored
    text is already there from when they copied it."""

    import win32clipboard as c

    _open_clipboard(c)
    try:
        _write_clipboard(c, text)
    finally:
        c.CloseClipboard()


def _write_clipboard(c, text) -> None:
    c.EmptyClipboard()
    if text:
        c.SetClipboardData(c.CF_UNICODETEXT, text)
        for name, value in _PRIVATE_FORMATS:
            c.SetClipboardData(c.RegisterClipboardFormat(name), value)


def restore_clipboard_text(text, ours: int, sequence=None) -> bool:
    """Put the user's prior clipboard back, unless they copied something
    since Orbyn set its text (the change counter moved from OURS). Checked
    and written while the clipboard is held open, so a copy cannot slip in
    between the check and the write. Returns whether it restored."""

    import win32clipboard as c

    _open_clipboard(c)
    try:
        if (sequence or clipboard_sequence)() != ours:
            return False  # the user's newer copy stays
        _write_clipboard(c, text)
        return True
    finally:
        c.CloseClipboard()


def clipboard_sequence() -> int:
    """Windows' clipboard change counter: it moves on every new copy."""

    get = _user32.GetClipboardSequenceNumber
    get.restype = wintypes.DWORD
    return get()


#: The clipboard restore still running from the last paste_text, if any.
_restoring: list[threading.Thread] = []


def _in_background(job) -> None:
    """Run JOB on a thread perform() does not wait for. Not a daemon: a
    session that quits right after a paste still puts the clipboard back."""

    thread = threading.Thread(target=job, name="OrbynClipboardRestore")
    _restoring[:] = [thread]
    thread.start()


def _quietly(set_clip, *args) -> None:
    try:
        set_clip(*args)
    except Exception:
        pass  # a locked clipboard at restore time must not propagate
        #       or mask the paste's own error (tier-1 review followup)


def buttons_swapped() -> bool:
    """Windows is set to a left-handed mouse: the physical right button is the
    one that clicks. SendInput and GetAsyncKeyState both speak of physical ones."""

    return bool(_user32.GetSystemMetrics(23))  # SM_SWAPBUTTON


def click_at(x: int, y: int) -> None:
    left = _user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
    top = _user32.GetSystemMetrics(77)
    width = max(2, _user32.GetSystemMetrics(78))
    height = max(2, _user32.GetSystemMetrics(79))
    dx = round((x - left) * 65535 / (width - 1))
    dy = round((y - top) * 65535 / (height - 1))
    events = []
    press = (_RIGHTDOWN, _RIGHTUP) if buttons_swapped() else (_LEFTDOWN, _LEFTUP)
    for flags in (_MOVE, *press):
        event = _INPUT(type=_INPUT_MOUSE)
        event.u.mi = _MOUSEINPUT(
            dx, dy, 0, flags | _ABSOLUTE | _VIRTUALDESK, 0, INPUT_SIGNATURE
        )
        events.append(event)
    _send(events)


#: After Ctrl+C the app gets this long to fill the clipboard.
COPY_TRIES, COPY_WAIT_S = 10, 0.02

#: How long a paste_text waits before putting the user's clipboard back
#: (was 0.2 s: a slow app could read the restored clipboard instead).
PASTE_SETTLE_S = 1.0


class UserBusy(PermissionError):
    """The user is holding a key or mouse button; try the step again later."""

    retry = True


#: Pointer travel (Manhattan, physical pixels) that counts as the person
#: taking the mouse back. Above a resting hand's jitter; tune on real use.
TAKEOVER_PX = 12


class TookOver(PermissionError):
    """The person moved the mouse while Orbyn was acting: Act stops."""


def _cursor_pos() -> tuple[int, int] | None:
    """The pointer now, or None when it cannot be read (secure desktop)."""

    point = wintypes.POINT()
    if not _user32.GetCursorPos(ctypes.byref(point)):
        return None
    return point.x, point.y


class Takeover:
    """Moving the mouse during Act hands control back (kill switch, beside
    ESC). Home is where the pointer was when Orbyn last left it; a move past
    TAKEOVER_PX from home is the person's. An unreadable pointer counts as a
    takeover (fail safe). ``arm`` re-homes while the person is deciding."""

    def __init__(self, cursor=None, keys=None):
        self._cursor = cursor or (lambda: _cursor_pos())  # late: tests patch it
        #: Physical key-downs so far (events.KeyWatch.count), or None: then
        #: only the mouse counts. A key pressed since arm() is a takeover.
        self._keys = keys
        self._home = self._cursor()
        self._pressed = keys() if keys else 0

    def arm(self) -> None:
        self._home = self._cursor()
        if self._keys:
            self._pressed = self._keys()

    def placed_at(self, rect) -> None:
        """After a step on ``rect``: re-home only if the pointer sits where
        Orbyn's click put it (the control's centre, as perform clicks).
        Anywhere else, the person moved it, and ``moved`` says so."""

        now = self._cursor()
        left, top, right, bottom = rect
        if (
            now is not None
            and _far(now, ((left + right) // 2, (top + bottom) // 2)) <= TAKEOVER_PX
        ):
            self._home = now

    def keys_settled(self) -> None:
        """Forget keys pressed so far: the key that approved the plan may
        be counted after arm() and before the first acting tick."""

        if self._keys:
            self._pressed = self._keys()

    def moved(self) -> bool:
        if self._keys and self._keys() != self._pressed:
            return True  # the person pressed a key
        now = self._cursor()
        return now is None or self._home is None or _far(now, self._home) > TAKEOVER_PX


def _far(a, b) -> int:
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def held_input() -> bool:
    """True while any key or mouse button is physically down (GetAsyncKeyState
    high bit; toggle state such as Caps Lock is ignored, and so are media keys).
    ESC is never read
    here: each read clears its "pressed since last call" bit, and the session's
    ESC poll needs that bit to catch a quick tap (review of 436d779)."""

    return any(
        _user32.GetAsyncKeyState(vk) & 0x8000
        for vk in range(1, 255)
        if vk != _VK_ESCAPE and vk not in _MEDIA_KEYS
    )


def wait_for_release(held, pause) -> None:
    """Return once nothing is held; raise UserBusy if something still is
    after MAX_HELD_WAIT_S."""

    for _ in range(round(MAX_HELD_WAIT_S / 0.05)):  # a count: floats drift
        if not held():
            return
        pause(0.05)
    if held():
        raise UserBusy("you are holding a key or mouse button, so Orbyn is waiting")


def _foreground_root() -> int:
    hwnd = _user32.GetForegroundWindow()
    return _user32.GetAncestor(hwnd, 2) if hwnd else 0  # GA_ROOT


def _focused_runtime_id() -> tuple[int, ...]:
    """UI Automation runtime id of the element with keyboard focus, or ()."""

    try:
        from pywinauto.uia_defines import IUIA

        element = IUIA().iuia.GetFocusedElement()
        return tuple(int(v) for v in element.GetRuntimeId())
    except Exception:
        return ()


def _editable_at_cursor() -> bool:
    """True only when the text at the cursor says it can be edited. Not
    Value.IsReadOnly: Word answers True there for every page (25 Dec)."""

    try:
        from pywinauto.uia_defines import IUIA

        uia = IUIA()
        pattern = uia.iuia.GetFocusedElement().GetCurrentPattern(10014)  # TextPattern
        selection = pattern.QueryInterface(uia.UIA_dll.IUIAutomationTextPattern).GetSelection()
        # 40015: IsReadOnly; mixed or unsupported is an object, never False
        return selection.Length > 0 and selection.GetElement(0).GetAttributeValue(40015) is False
    except Exception:
        return False


def _elevated(pid: int | None = None) -> bool | None:
    """True if the process runs elevated; None if it cannot be asked."""

    kernel32, advapi32 = ctypes.WinDLL("kernel32"), ctypes.WinDLL("advapi32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    advapi32.OpenProcessToken.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    )  # fmt: skip
    advapi32.GetTokenInformation.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    )  # fmt: skip
    process = (
        kernel32.GetCurrentProcess()
        if pid is None
        else kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED_INFORMATION
    )
    if not process:
        return None
    token = wintypes.HANDLE()
    try:
        if not advapi32.OpenProcessToken(process, 0x0008, ctypes.byref(token)):
            return None
        value, size = wintypes.DWORD(), wintypes.DWORD()
        ok = advapi32.GetTokenInformation(
            token,
            20,
            ctypes.byref(value),
            4,
            ctypes.byref(size),  # TokenElevation
        )
        kernel32.CloseHandle(token)
        return bool(value.value) if ok else None
    finally:
        if pid is not None:
            kernel32.CloseHandle(process)


def blocker(x: int, y: int, window: int | None = None) -> str | None:
    """Why input at (x, y) must not be sent now, or None (D182; the checks
    Dodaios makes before input). The secure desktop (UAC prompt, lock
    screen) swallows input; an elevated window drops input from a
    non-elevated sender (UIPI), so a click would silently do nothing. With
    WINDOW (the bound window the control was observed in), the point must
    also land on a window of that app: another app's window on top would
    take the click (Aside's computer-use helper refuses the same case).
    Click-through windows, such as Orbyn's own overlay, are not hit."""

    desktop = _user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not desktop:
        return "the screen is locked or a Windows security prompt is open"
    name = ctypes.create_unicode_buffer(64)
    _user32.GetUserObjectInformationW(desktop, 2, name, 128, None)  # UOI_NAME
    _user32.CloseDesktop(desktop)
    if name.value.casefold() != "default":
        return "the screen is locked or a Windows security prompt is open"
    hwnd = _user32.WindowFromPoint(wintypes.POINT(x, y))
    root = _user32.GetAncestor(hwnd, 2) if hwnd else 0  # GA_ROOT
    pid = wintypes.DWORD()
    if root:
        _user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
    if pid.value and _elevated(pid.value) and not _elevated():
        return "that window runs as administrator; Orbyn cannot act in it"
    if window is not None and not _on_bound_window(root, window):
        return "that control is off screen or covered by another window"
    return None


# --- open and close (D215): only for the person's own words, or the app the
# plan card names; never something a model wrote -----------------------------


def front_window() -> int:
    return _foreground_root()


def is_own(hwnd: int) -> bool:
    import os

    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
    return pid.value == os.getpid()


def bring_forward(hwnd: int) -> None:
    """Put HWND in front; the caller looks whether it worked. Through UI
    Automation, since Windows refuses SetForegroundWindow from a program that
    is not in front itself. On its own thread: a hung app must not hold Stop."""

    import threading

    def focus():
        import pythoncom

        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        try:
            from pywinauto import Desktop

            Desktop(backend="uia").window(handle=hwnd).element_info.element.SetFocus()
        except Exception:  # noqa: BLE001 - not in front: the caller sees it
            pass

    if _user32.IsIconic(wintypes.HWND(hwnd)):
        _user32.ShowWindowAsync(wintypes.HWND(hwnd), 9)  # SW_RESTORE
    worker = threading.Thread(target=focus, daemon=True)
    worker.start()
    worker.join(0.4)  # D020: Stop is read again within half a second


def may_act() -> None:
    from ghostcursor import policy

    if policy.act_disabled():
        raise PermissionError("Your organisation allows Orbyn to guide, not act.")


def open_target(target: str) -> None:
    """Open a Start menu app, a known folder or an https page. Never a path
    or a command line, so words can only open what a click could."""

    import os

    from ghostcursor import audit, policy

    may_act()
    if not target.startswith(("shell:", "https://")):
        raise PermissionError("Orbyn opens only installed apps, your folders and web pages.")
    if policy.allowed_apps() is not None or policy.blocked_apps():
        # The Start menu gives no program name to hold against the list.
        raise PermissionError("Your organisation limits which apps Orbyn may use: open it yourself.")
    try:
        os.startfile(target)
    except OSError:  # Windows' own words hold the target, which can be a path (rule 6)
        raise ValueError("Windows could not open it.") from None
    audit.record("act_step", via="command", action="open", outcome="done")


def _editor() -> str | None:
    """VS Code, which asks before it trusts a folder it has not seen. From its
    own install places only: a search could find a "code" in a project."""

    import os

    for place in (r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe", r"%ProgramFiles%\Microsoft VS Code\Code.exe"):
        if os.path.isfile(exe := os.path.expandvars(place)):
            return exe
    return None


def _project(folder):
    """FOLDER, checked: directly inside one the person added, or itself one
    they connected (D219; kept resolved, so a link put there later is not it)."""

    from pathlib import Path

    from ghostcursor import policy, settings

    may_act()
    path = Path(folder).resolve()
    added = path.parent in [Path(p).resolve() for p in settings.project_folders()]
    if not (added or path in [Path(p) for p in settings.connected_projects()]) or not path.is_dir():
        raise PermissionError("Orbyn opens only projects in the folders you added or connected.")
    if policy.allowed_apps() is not None or policy.blocked_apps():
        raise PermissionError("Your organisation limits which apps Orbyn may use: open it yourself.")
    return path


def open_project(folder, *, editor: bool = True) -> str:
    """Open a project's folder (D216) in the code editor, or in Explorer if
    there is none or it was asked for. Only a folder directly inside one the
    person added, or one they connected (D219); the folder is shown, and nothing in it is run. Returns what
    it was opened in."""

    import os
    import subprocess

    from ghostcursor import audit

    path = _project(folder)
    exe = _editor() if editor else None
    try:
        if exe:
            # Started from an editor's own terminal, this would make it a plain Node.
            env = {k: v for k, v in os.environ.items() if k != "ELECTRON_RUN_AS_NODE"}
            subprocess.Popen([exe, str(path)], env=env, close_fds=True)
        else:
            os.startfile(str(path) + os.sep)  # the folder, never a program of that name
    except OSError:
        raise ValueError("Windows could not open that project.") from None
    audit.record("act_step", via="command", action="open", outcome="done")
    return "VS Code" if exe else "File Explorer"


def _claude() -> str | None:
    """Claude Code, from its own install place only (see ``_editor``)."""

    import os

    exe = os.path.expandvars(r"%USERPROFILE%\.local\bin\claude.exe")
    return exe if os.path.isfile(exe) else None


def private_part(path) -> str:
    """The private project PATH is, is inside of, or has inside it; else ""."""

    from ghostcursor import settings

    path = path.resolve()
    near = [p for p in settings.private_folders() if path.is_relative_to(p) or p.is_relative_to(path)]
    return near[0].name if near else ""


def claude_ready(folder) -> tuple:
    """(claude.exe, the project's folder, its environment), or the reason why
    Claude Code may not work there. Every start goes through here."""

    import os

    from ghostcursor import policy

    path = _project(folder)
    if not policy.allows("anthropic"):  # the person's own switch, or the organisation's
        raise PermissionError(f"Claude Code sends code to Anthropic: {policy.why_offline('that')}.")
    if private := private_part(path):
        raise PermissionError(f"{private} is kept private, and Claude Code sends code to Anthropic. Turn off Keep private first.")
    exe = _claude()
    if exe is None:
        raise ValueError("Claude Code is not installed on this PC.")
    env = {
        k: v for k, v in os.environ.items()
        if not k.upper().startswith(("CLAUDE", "_PYI", "_MEI"))
        and (not k.upper().endswith("_API_KEY") or k.upper() == "ANTHROPIC_API_KEY")  # other providers' keys stay here
    }  # fmt: skip
    return exe, path, env


def open_claude(folder, session: str = "") -> None:
    """Claude Code in a project, in its own visible window, for the person to
    use themselves (D217); SESSION goes on with the talk Orbyn had (D218)."""

    import re
    import subprocess

    from ghostcursor import audit

    exe, path, env = claude_ready(folder)
    if session and not re.fullmatch(r"[0-9a-f-]{36}", session):
        raise ValueError("That conversation was not found.")
    try:
        subprocess.Popen([exe, "--permission-mode", "manual", *(["--resume", session] if session else [])], cwd=str(path), env=env,
                         close_fds=True, creationflags=subprocess.CREATE_NEW_CONSOLE)  # fmt: skip
    except OSError:
        raise ValueError("Windows could not start Claude Code.") from None
    audit.record("act_step", via="command", action="open", outcome="done")


_MEDIA = {"play_pause": 0xB3, "next": 0xB0, "previous": 0xB1}


def media_key(name: str) -> None:
    """The keyboard's own play, next or previous key; no other."""

    may_act()
    vk = _MEDIA[name]
    _send([_key(vk), _key(vk, up=True)])


def resize_window(hwnd: int, how: str) -> None:
    from ghostcursor.harness.binding import denied, identify

    may_act()
    identity = identify(hwnd)
    if identity is None:
        raise ValueError("That window is already gone.")
    if denied(identity.executable):
        raise PermissionError(f"Orbyn may not touch {identity.executable}.")
    _user32.ShowWindowAsync(wintypes.HWND(hwnd), {"minimise": 6, "maximise": 3}[how])


def show_desktop() -> None:
    import win32com.client

    may_act()
    win32com.client.Dispatch("Shell.Application").MinimizeAll()


def lock_pc() -> None:
    may_act()
    if not _user32.LockWorkStation():
        raise ValueError("Windows would not lock.")


def close_window(hwnd: int) -> None:
    """Ask the window to close, as its X does: the app may ask about unsaved
    work. Never ends a program by force."""

    from ghostcursor import audit
    from ghostcursor.harness.binding import denied, identify, is_terminal

    may_act()
    identity = identify(hwnd)
    if identity is None:
        raise ValueError("That window is already gone.")
    if denied(identity.executable):
        raise PermissionError(f"Orbyn may not touch {identity.executable}.")
    if is_terminal(identity.executable, hwnd):  # its X ends what runs in it, unasked
        raise PermissionError("Something may be running in that command line: close it yourself.")
    if _elevated(identity.pid) and not _elevated():
        raise PermissionError("That window runs as administrator; Orbyn cannot close it.")
    if not _user32.PostMessageW(wintypes.HWND(hwnd), 0x0010, 0, 0):  # WM_CLOSE
        raise PermissionError("Windows did not let Orbyn close that window.")
    audit.record("act_step", via="command", action="close", app=identity.executable, outcome="done")


def _on_bound_window(root: int, window: int) -> bool:
    """True if ROOT, the top-level window under the point, is the bound
    window, a window it owns (its dialogs), or a menu on its UI thread.
    Another window of the same app (a second presentation) is not."""

    bound = _user32.GetAncestor(window, 2) if window else 0  # GA_ROOT
    if not root or not bound:
        return False
    owner = root
    for _ in range(16):  # owner chains are short; a cycle must not hang
        if not owner:
            break
        if owner == bound:
            return True
        owner = _user32.GetWindow(owner, 4)  # GW_OWNER
    name = ctypes.create_unicode_buffer(16)
    _user32.GetClassNameW(root, name, 16)
    return name.value == "#32768" and _user32.GetWindowThreadProcessId(
        root, None
    ) == _user32.GetWindowThreadProcessId(bound, None)


#: How long a press without the mouse may take to find its control (D196).
#: Under D020's half second, so Stop is read again in time; a slow tree
#: simply falls back to the mouse, since nothing was pressed.
SEMANTIC_WAIT_S = 0.4


def _uia_press(window: int, target):
    """The UI Automation action for ``target`` (Invoke, else select, else
    toggle) as a zero-argument callable, or None. Found by name in the bound
    window, then matched by runtime id: exactly one element, enabled and on
    screen. Runs on press_without_mouse's own worker, never the UI thread."""

    from pywinauto.uia_defines import IUIA, get_elem_interface

    name = target.name or ""
    if not name or not window:
        return None
    uia = IUIA()
    root = uia.iuia.ElementFromHandle(window)
    cond = uia.iuia.CreatePropertyCondition(uia.UIA_dll.UIA_NamePropertyId, name)
    found = root.FindAll(uia.tree_scope["descendants"], cond)
    want = tuple(target.runtime_id)
    hits = [
        e
        for e in (found.GetElement(i) for i in range(found.Length))
        if tuple(int(v) for v in e.GetRuntimeId()) == want
    ]
    if len(hits) != 1:
        return None
    element = hits[0]
    if not element.CurrentIsEnabled or element.CurrentIsOffscreen:
        return None
    for pattern, method in (
        ("Invoke", "Invoke"),
        ("SelectionItem", "Select"),
        ("Toggle", "Toggle"),
    ):
        try:
            return getattr(get_elem_interface(element, pattern), method)
        except Exception:
            continue
    return None


def _escape_down() -> bool:
    """ESC is down or was tapped since the last read. Reading clears the
    tap bit, so only a caller that then stops the session may use this."""

    return bool(_user32.GetAsyncKeyState(_VK_ESCAPE) & 0x8001)


def press_without_mouse(
    window: int,
    target,
    *,
    find=_uia_press,
    wait=SEMANTIC_WAIT_S,
    escape=None,
    held=None,
) -> bool:
    """Press the observed control through UI Automation, the pointer left
    where the person put it (D196). True: the press was made (or is still
    being answered), so the caller must not click as well. False: nothing was
    pressed, so the mouse may do the step. Raises when the control refused
    a press that was made, since then nobody knows what happened."""

    escape = escape or _escape_down
    held = held or held_input
    lock = threading.Lock()
    state = {"cancelled": False, "started": False, "error": None, "stop": None}

    def run():
        import pythoncom

        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
        try:
            press = find(window, target)
            if press is None:
                return
            with lock:  # never press once the caller has given up waiting
                if state["cancelled"]:
                    return
                # The lookup took time: ESC (rule 4) and a held key or button
                # are read again right before the press, not only before it.
                if escape():
                    state["stop"] = "escape"
                    return
                if held():
                    state["stop"] = "held"
                    return
                state["started"] = True
                _count_input()
            press()
        except Exception as exc:
            state["error"] = exc
        finally:
            pythoncom.CoUninitialize()

    worker = threading.Thread(target=run, name="act-uia", daemon=True)
    worker.start()
    worker.join(wait)
    with lock:
        state["cancelled"] = True
        started, stop = state["started"], state["stop"]
    if stop == "escape":
        raise PermissionError("ESC was pressed, so nothing was pressed")
    if stop == "held":
        raise UserBusy("you are holding a key or mouse button, so Orbyn is waiting")
    if started and not worker.is_alive() and state["error"] is not None:
        raise PermissionError(
            "the control did not take the press; Orbyn stopped rather than click as well"
        )
    return started


def perform(
    step,
    target,
    *,
    window: int,
    send=_send,
    click=click_at,
    pause=time.sleep,
    check=blocker,
    set_clip=set_clipboard_text,
    get_clip=get_clipboard_text,
    focus=None,
    held=None,
    later=_in_background,
    focused_id=None,
    editable=None,
    clip_seq=clipboard_sequence,
    press=None,
    took_over=None,
) -> str:
    """Do ``step`` on ``target`` (a Candidate in the latest frame); returns a
    short description for the status line. ``window`` is the bound window
    ``target`` was observed in: required, so no caller can skip the check
    that the point and the focus are still on that window. ``took_over``
    (the mouse takeover): read again right before the pointer or the
    control is touched, after any wait above, so Orbyn's click never puts
    the pointer back over the person's move and hides it."""

    from ghostcursor import policy

    if policy.act_disabled():  # D180: the organisation allows guidance only
        raise PermissionError("your organisation allows Orbyn to guide, not act")
    if not window:
        raise PermissionError("no bound window, so Orbyn will not act")
    left, top, right, bottom = target.rect
    x, y = (left + right) // 2, (top + bottom) // 2
    action = step.action
    if action == "none":
        return "nothing to do"
    for pending in _restoring:  # a paste still restoring finishes first, so a
        # later paste never reads Orbyn's own text as the user's. Bounded:
        # the session reads ESC between tries (rule 4; review 26 Nov).
        pending.join(0.05)
        if pending.is_alive():
            raise UserBusy("Orbyn is finishing the last paste")
    if action == "type_focused":
        # Dictation (D188): type into the field the user clicked, where the
        # user left the caret. Never clicks (a click would move the caret);
        # never a line break (Enter can send a message). Not in the plan
        # schema, so a model cannot ask for it.
        if not step.text or not step.text.isprintable():  # no Enter, Tab, ESC
            raise ValueError("dictation is typed as one line of plain text")
        wait_for_release(held or held_input, pause)
        reason = check(x, y, window)
        if reason:
            raise PermissionError(reason)
        if window is None or not _on_bound_window(
            (focus or _foreground_root)(), window
        ):
            raise PermissionError(
                "that window is no longer in front, so nothing was typed"
            )
        if (focused_id or _focused_runtime_id)() != target.runtime_id:
            raise PermissionError(
                "the cursor moved to another field, so nothing was typed"
            )
        if target.control_type == "Document" and not (editable or _editable_at_cursor)():
            raise PermissionError("that page cannot be edited, so nothing was typed")
        send(text_events(step.text))
        return f"typed {len(step.text)} characters"
    if action == "keys":
        events = chord_events(step.text)  # validate before touching anything
    if action == "paste_text" and step.text:
        saved = get_clip()  # refuses a picture or files before anything is sent
    wait_for_release(held or held_input, pause)
    reason = check(x, y, window)
    if reason:
        raise PermissionError(reason)
    if took_over is not None and took_over():
        raise TookOver("you moved the mouse, so Orbyn stopped")
    if action == "click":
        if press is None:
            from ghostcursor import settings

            press = press_without_mouse if settings.act_without_mouse() else None
        if press is not None:
            if press(window, target):  # D196: the pointer stays put
                return (
                    f"pressed {target.name or target.control_type} (without the mouse)"
                )
            reason = check(x, y, window)  # the lookup took time: look again
            if reason:
                raise PermissionError(reason)
            if took_over is not None and took_over():  # and the mouse again
                raise TookOver("you moved the mouse, so Orbyn stopped")
    click(x, y)  # every other action starts by focusing the observed control
    if action == "click":
        return f"clicked {target.name or target.control_type}"
    pause(0.15)  # let focus land before keys arrive
    # A toast or another app may take focus in that gap; keys must not follow it.
    if window is not None and not _on_bound_window(
        (focus or _foreground_root)(), window
    ):
        raise PermissionError("focus moved to another window, so nothing was typed")
    if action == "type":
        send(text_events(step.text))
        return f"typed {len(step.text)} characters"
    if action == "paste":
        send(chord_events("ctrl+v"))
        return "pasted"
    if action == "paste_text":
        # Cross-app context carry (D182 activation): put text Orbyn holds on the
        # clipboard, paste it into the observed control, then restore the user's
        # prior clipboard so Orbyn's text is never left behind. The content is
        # Orbyn's to paste (from the plan/brief), not read from the screen.
        if not step.text:
            return "nothing to paste"
        try:
            set_clip(step.text)
            ours = clip_seq()
            send(chord_events("ctrl+v"))
        except BaseException:
            _quietly(set_clip, saved)  # always restore, even if the paste raised
            raise

        def restore():
            # Off the step, so it costs Stop nothing. A fixed wait, not an
            # acknowledgement: an app that reads every new clipboard at once
            # (Remote Desktop's sync did on this PC) would fake one, and the
            # user's restored clipboard would be pasted (review 26 Nov).
            pause(PASTE_SETTLE_S)
            if set_clip is set_clipboard_text:  # the real clipboard: one held check
                _quietly(restore_clipboard_text, saved, ours, clip_seq)
            elif clip_seq() == ours:  # an injected clipboard (tests)
                _quietly(set_clip, saved)

        later(restore)  # off the step, so Stop is read again within D020's 0.5 s
        return f"pasted {len(step.text)} characters"
    if action == "copy":
        # The click above cleared whatever was selected in a text field, and
        # the step is to copy the control's text: select it first.
        before = clip_seq()
        if getattr(target, "control_type", "") in ("Edit", "ComboBox"):
            send(chord_events("ctrl+a"))
        send(chord_events("ctrl+c"))
        for _ in range(COPY_TRIES):  # inside D020's 0.5 s with the waits above
            if clip_seq() != before:
                return "copied the selection"
            pause(COPY_WAIT_S)
        if clip_seq() != before:
            return "copied the selection"
        # Going on would paste whatever the person copied last (a password).
        raise PermissionError("nothing was copied, so the clipboard still holds what was there before")
    send(events)
    return f"pressed {step.text}"
