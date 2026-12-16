"""Event-driven change detection: Windows WinEvents from the bound apps wake
the observer at once, so a click's effect is read without waiting out the
observer's rest (latency). Out-of-context hooks on one thread with its own
message pump; only the bound apps' processes; never location changes (they
fire on every pointer and caret move). Reads nothing itself and sends no
input: an event only calls ``poke``. If hooks cannot be installed, polling
alone carries on, as before.
"""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes

EVENT_OBJECT_LOCATIONCHANGE = 0x800B
#: (first, last) event ids hooked: show, hide, reorder, focus; state;
#: name, description, value. LOCATIONCHANGE (0x800B) is deliberately not.
RANGES = ((0x8002, 0x8005), (0x800A, 0x800A), (0x800C, 0x800E))

_WINEVENT_OUTOFCONTEXT, _WINEVENT_SKIPOWNPROCESS = 0x0000, 0x0002
_WM_QUIT = 0x0012
_PROC = ctypes.WINFUNCTYPE(
    None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND, wintypes.LONG,
    wintypes.LONG, wintypes.DWORD, wintypes.DWORD,
)  # fmt: skip


def _install(pid: int, lo: int, hi: int, callback) -> list:  # pragma: no cover - desktop
    user32 = ctypes.windll.user32
    user32.SetWinEventHook.restype = wintypes.HANDLE
    handle = user32.SetWinEventHook(
        lo, hi, None, callback, pid, 0, _WINEVENT_OUTOFCONTEXT | _WINEVENT_SKIPOWNPROCESS
    )
    if not handle:
        raise OSError(f"SetWinEventHook failed for events {lo:#x}-{hi:#x}")
    return [handle]


def _uninstall(handle) -> None:  # pragma: no cover - desktop
    ctypes.windll.user32.UnhookWinEvent(handle)


def _pump(stop: threading.Event) -> None:  # pragma: no cover - desktop
    """Deliver out-of-context events on this thread until WM_QUIT."""

    msg = wintypes.MSG()
    user32 = ctypes.windll.user32
    while not stop.is_set() and user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


class ChangeHook(threading.Thread):
    """Calls ``poke()`` when a bound app (by process id) reports a change."""

    def __init__(self, pids, poke, *, install=None, uninstall=None, pump=None):
        super().__init__(name="harness-events", daemon=True)
        # pid 0 would hook every process on the desktop (review): never.
        self.pids = frozenset(int(p) for p in pids if int(p) > 0)
        self.poke = poke
        # Resolved now, not at definition, so a test can stub the module's own.
        self._install = install or _install
        self._uninstall = uninstall or _uninstall
        self._pump = pump or _pump
        self._stop_event = threading.Event()
        self._thread_id = 0
        self.failed = False
        # Kept on the instance: a collected callback would crash the hook.
        self._callback = _PROC(lambda hook, event, hwnd, obj, child, thread, at: self.on_event_from(hwnd))

    def on_event_from(self, hwnd) -> None:  # pragma: no cover - desktop
        pid = wintypes.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        self.on_event(pid.value)

    def on_event(self, pid: int) -> None:
        if pid in self.pids:
            self.poke()

    def run(self) -> None:
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        handles = []
        try:
            for pid in self.pids:
                for lo, hi in RANGES:
                    handles += self._install(pid, lo, hi, self._callback)
        except Exception:
            self.failed = True  # polling alone carries on
        try:
            if not self.failed and handles:  # no hooks: no queue to wake, skip the pump
                self._pump(self._stop_event)
        finally:
            for handle in handles:
                try:
                    self._uninstall(handle)
                except Exception:
                    pass

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread_id:  # wake GetMessageW
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
