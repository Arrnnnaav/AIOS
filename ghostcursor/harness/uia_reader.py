"""Read one bound window's controls through UI Automation, within a time budget.

Runs ONLY on the perception worker thread (D021): it touches COM, and a hung
target can block a UIA call for tens of seconds. The budget is checked between
elements; a read that runs out returns what it has and says so, and a window
that has gone returns nothing. Only frozen primitives leave this module.
"""

from __future__ import annotations

import time
from typing import Callable

from ghostcursor.harness.frame import ALLOWED_TYPES, RawControl, Rect

#: Default per-window read budget in seconds.
DEFAULT_BUDGET_S = 2.5


def _rect(value) -> Rect | None:
    try:
        return (int(value.left), int(value.top), int(value.right), int(value.bottom))
    except Exception:
        return None


def _is_password(info) -> bool:
    try:
        return bool(info.element.CurrentIsPassword)
    except Exception:
        return False


def _is_offscreen(info) -> bool:
    try:
        return bool(info.element.CurrentIsOffscreen)
    except Exception:
        return not getattr(info, "visible", True)


#: UIA property ids: SelectionItem.IsSelected, Toggle.ToggleState,
#: ExpandCollapse.ExpandCollapseState.
_STATE_PROPERTIES = (("selected", 30079), ("toggle", 30086), ("expand", 30070))


def _state(info) -> str:
    """Compact pattern state. Only bool/int values count: an unsupported
    pattern returns a COM sentinel whose repr changes between reads, which
    would look like a state change that never happened."""

    parts = []
    for label, property_id in _STATE_PROPERTIES:
        try:
            value = info.element.GetCurrentPropertyValue(property_id)
        except Exception:
            continue
        if isinstance(value, (bool, int)):
            parts.append(f"{label}={int(value)}")
    return ";".join(parts)


#: Value.Value: read only for these types, and only its LENGTH is kept, to
#: see a typing step land (never the text, rule 6). A Document is left out:
#: its value can be a whole file.
_VALUE_PROPERTY = 30045
_VALUE_TYPES = ("Edit", "ComboBox")


#: Taller than this (physical px) an Edit is a document body, not a field:
#: its whole value would cross processes on every read (review). ponytail:
#: height stands in for "multi-line"; read ES_MULTILINE if a field is missed.
MAX_FIELD_HEIGHT_PX = 120


def _value_len(info, control_type: str, password: bool, rect=None) -> int | None:
    """The length of the control's value, or None when it is not read."""

    if password or control_type not in _VALUE_TYPES:
        return None
    if rect is not None and rect[3] - rect[1] > MAX_FIELD_HEIGHT_PX:
        return None
    try:
        value = info.element.GetCurrentPropertyValue(_VALUE_PROPERTY)
    except Exception:
        return None
    return len(value) if isinstance(value, str) else None


def _focused(info) -> bool:
    try:
        return bool(info.element.CurrentHasKeyboardFocus)
    except Exception:
        return False


def read_window(
    hwnd: int,
    *,
    budget_s: float = DEFAULT_BUDGET_S,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[Rect | None, tuple[RawControl, ...], bool]:
    """``(window_rect, controls, timed_out)`` for one top-level window.
    ``timed_out``: the read is partial (over its budget, or it broke off)."""

    try:
        from pywinauto import Desktop

        window = Desktop(backend="uia").window(handle=hwnd)
        root = window.element_info
        window_rect = _rect(root.rectangle)
        descendants = root.iter_descendants()
    except Exception:
        return None, (), False

    deadline = clock() + budget_s
    controls: list[RawControl] = []
    timed_out = False
    try:
        for info in descendants:
            if clock() > deadline:
                timed_out = True
                break
            try:
                control_type = info.control_type or ""
                if control_type not in ALLOWED_TYPES:
                    continue
                rect = _rect(info.rectangle)
                runtime_id = tuple(int(v) for v in (info.runtime_id or ()))
                if rect is None or not runtime_id:
                    continue
                password = _is_password(info)
                controls.append(
                    RawControl(
                        runtime_id=runtime_id,
                        name=info.name or "",
                        control_type=control_type,
                        rect=rect,
                        enabled=bool(info.enabled),
                        offscreen=_is_offscreen(info),
                        is_password=password,
                        state=_state(info),
                        focused=_focused(info),
                        value_len=_value_len(info, control_type, password, rect),
                    )
                )
            except Exception:
                continue  # controls vanish mid-walk
    except Exception:
        timed_out = True  # the walk broke off: what it did not reach is not gone
    return window_rect, tuple(controls), timed_out


#: Word's page and the RichEdit controls (Notepad). A web page or a PDF is a
#: Document too, but typed letters are commands there ("e" archives in Gmail).
_WRITING_CLASSES = ("_wwg", "richedit")


def _editable_at_cursor(element) -> bool:
    """True only when the text at the cursor says it can be edited. Not
    Value.IsReadOnly: Word answers True there for every page (25 Dec)."""

    from pywinauto.uia_defines import IUIA

    pattern = element.GetCurrentPattern(10014)  # TextPattern
    selection = pattern.QueryInterface(IUIA().UIA_dll.IUIAutomationTextPattern).GetSelection()
    # 40015: IsReadOnly; mixed or unsupported is an object, never False
    return selection.Length > 0 and selection.GetElement(0).GetAttributeValue(40015) is False


def focused_document(hwnd: int) -> RawControl | None:
    """The page the cursor is in, when window HWND is a text editor (Word,
    Notepad), else None. For dictation: a frame never lists Documents."""

    try:
        import win32gui
        from pywinauto.uia_defines import IUIA
        from pywinauto.uia_element_info import UIAElementInfo

        info = UIAElementInfo(IUIA().iuia.GetFocusedElement())
        if (
            info.control_type != "Document"
            or not (info.class_name or "").lower().startswith(_WRITING_CLASSES)
            or win32gui.GetAncestor(info.handle or 0, 2) != hwnd  # GA_ROOT
            or not _editable_at_cursor(info.element)
        ):
            return None
        rect = _rect(info.rectangle)
        runtime_id = tuple(int(v) for v in (info.runtime_id or ()))
        if rect is None or not runtime_id:
            return None
        return RawControl(
            runtime_id=runtime_id,
            name=info.name or "",  # a console panel says so in its name
            control_type="Document",
            rect=rect,
            enabled=bool(info.enabled),
            offscreen=_is_offscreen(info),
            is_password=_is_password(info),
            focused=True,
        )
    except Exception:
        return None


#: The top-level window class of Chrome, Edge and Electron apps.
CHROMIUM_CLASS = "Chrome_WidgetWin_1"


def wake_web_page(hwnd: int) -> None:
    """Make a Chromium window show its page to UI Automation. It leaves the
    page out of its tree until a client asks what is at a point on it; a walk
    alone never finds it (measured 10 Dec on Edge and Chrome: no page control
    before, all of them after). Read-only, on the observer's thread, and only
    where this window itself is at the point, so no other app is asked."""

    try:
        import win32con
        import win32gui
        from pywinauto.uia_defines import IUIA

        if win32gui.GetClassName(hwnd) != CHROMIUM_CLASS:
            return
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        # The middle first, then the quarters: another window (Orbyn's own,
        # say) may lie over part of the page.
        for x, y in ((2, 2), (1, 2), (3, 2), (2, 3), (1, 3), (3, 3)):
            at = (left + (right - left) * x // 4, top + (bottom - top) * y // 4)
            if win32gui.GetAncestor(win32gui.WindowFromPoint(at), win32con.GA_ROOT) == hwnd:
                IUIA().iuia.ElementFromPoint(IUIA().ui_automation_client.tagPOINT(*at))
                return
    except Exception:
        pass  # the walk still reads whatever the window shows


def is_minimized(hwnd: int) -> bool:
    """A minimized window exposes only its title bar; the frame says so."""

    try:
        import win32gui

        return bool(win32gui.IsIconic(hwnd))
    except Exception:
        return False


#: Processes that host the frames of many unrelated apps (every UWP app's
#: window belongs to one ApplicationFrameHost), so their PID says nothing
#: about which app opened a window.
FRAME_HOSTS = frozenset({"applicationframehost.exe"})


def window_facts(hwnd: int, pid: int, executable: str = "") -> tuple[str, int]:
    """(title, the bound app's visible top-level windows) for verification.
    Both stay on this machine: titles carry document names. For a frame host
    only windows OWNED by the bound window count, since its PID is shared."""

    try:
        import win32con
        import win32gui
        import win32process

        title = win32gui.GetWindowText(hwnd)
        count = 0

        def visit(other, _):
            nonlocal count
            if not win32gui.IsWindowVisible(other):
                return True
            if executable in FRAME_HOSTS:
                if win32gui.GetWindow(other, win32con.GW_OWNER) == hwnd:
                    count += 1
            elif win32process.GetWindowThreadProcessId(other)[1] == pid:
                count += 1
            return True

        win32gui.EnumWindows(visit, None)
        return title, count
    except Exception:
        return "", 0
