"""Orbyn's face beside the user's own pointer. Idle, it is just the face: it
watches the pointer and blinks. When there is something to say a pill opens
from it: Listening (blue, rings), what Orbyn is working on (a small moon
circles it), Waiting for you, and how the run ended.

It follows the operating system's cursor position, never a model-supplied
point, and points at nothing, so rule 3 is untouched. It is click-through,
topmost, never activated and excluded from screen capture (so perception and
the D179 picture never see it). It draws only in WM_PAINT; its timer moves
the window and invalidates (rule 4). The island hides it when a full-screen
app is in front.

It has real per-pixel alpha: each frame is rendered (Pillow, 4x, then scaled
down) to a premultiplied bitmap that WM_PAINT hands to UpdateLayeredWindow,
so its edges are soft on any background, at the scaling of the monitor under
the pointer and beyond a large pointer. It glides after the pointer (ease)
instead of jumping. A colour-keyed window can only have hard, stepped edges."""

from __future__ import annotations

import ghostcursor.overlay.dpi  # noqa: F401  (rule 4: before any overlay)

import ctypes
import functools
import math
import time
from ctypes import wintypes

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import win32api
import win32con
import win32gui

from ghostcursor.overlay.window import ensure_class

CLASS = "OrbynCompanion"
PAD = 8  # clear space around the pill, for its shadow and the listening rings
OFFSET = (8, 10)  # the window's corner; the face is PAD inside, clear of the arrow
HEIGHT = 32  # the pill; the face sits in the round end nearest the pointer
FACE = 10.5  # the face's radius
MAX_TEXT = 190  # a longer label ends in an ellipsis
GLIDE = 0.06  # seconds: how quickly the face catches up with the pointer
OPEN_STEPS, OPEN_S = 5, 0.15  # the pill opening
STEP_S = 0.1  # one step of the moon or the rings
MOON_STEPS, RING_STEPS = 16, 12
TIMER_ID, TIMER_MS, MOVING_MS = 9, 30, 15
WDA_EXCLUDEFROMCAPTURE = 0x11
WM_DPICHANGED = 0x02E0
BG = (22, 24, 29, 240)  # RGBA: nearly opaque, so the pill reads on any app
TEXT = (249, 247, 242, 255)
HINT = (172, 175, 186, 255)
EDGE = (255, 255, 255, 38)  # a hairline that defines the pill on dark apps
EYES = (42, 23, 0, 255)
#: The face's shading, light to edge; amber is the app's own .orb.
SKINS = {
    "amber": ("#fff6df", "#ffdf97", "#ffb735", "#c9760a", "#a85f06"),
    "blue": ("#f3f9ff", "#c2e1ff", "#5fabff", "#2465bb", "#184c93"),
    "green": ("#f4ffec", "#c8f0b5", "#74d15c", "#378c25", "#266d18"),
    "red": ("#fff2ef", "#ffc4ba", "#f2675a", "#a82d1e", "#7f1e12"),
    "grey": ("#ffffff", "#e3e5ea", "#a9adb8", "#6a6e7a", "#50545e"),
}
WAITING = "Waiting for you"
ENDED = {"finished": "Done", "stopped": "Stopped", "failed": "Could not finish"}
SKIN = {"Listening": "blue", "Done": "green", "Stopped": "grey", "Could not finish": "red"}
RINGS = ("Listening", WAITING)
#: Runs that take over the screen, where Esc always stops (rule 4).
ESC_STOPS = ("Acting", "Guiding", "Doing it")
SMOOTH = 4  # shapes are drawn this many times larger, then scaled down
ULW_ALPHA, AC_SRC_ALPHA = 2, 1
#: Click-through, always on top, never in Alt+Tab, never takes focus.
EX_STYLE = (
    win32con.WS_EX_LAYERED
    | win32con.WS_EX_TRANSPARENT
    | win32con.WS_EX_TOPMOST
    | win32con.WS_EX_TOOLWINDOW
    | win32con.WS_EX_NOACTIVATE
)
_windows: dict[int, "Companion"] = {}
_scale = 1.0  # display scaling (DPI / 96); sizes are 96-DPI design units

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SetTimer.argtypes = (
    wintypes.HWND,
    ctypes.c_size_t,
    wintypes.UINT,
    ctypes.c_void_p,
)
_user32.SetTimer.restype = ctypes.c_size_t
_user32.SetWindowDisplayAffinity.argtypes = (wintypes.HWND, wintypes.DWORD)
_user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
_user32.KillTimer.argtypes = (wintypes.HWND, ctypes.c_size_t)
_user32.KillTimer.restype = wintypes.BOOL
_user32.GetDC.argtypes = (wintypes.HWND,)
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)


class _Size(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class _Blend(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BitmapInfo(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
        ("bmiColors", wintypes.DWORD * 3),
    ]


_user32.UpdateLayeredWindow.argtypes = (
    wintypes.HWND,
    wintypes.HDC,
    ctypes.c_void_p,
    ctypes.POINTER(_Size),
    wintypes.HDC,
    ctypes.POINTER(wintypes.POINT),
    wintypes.DWORD,
    ctypes.POINTER(_Blend),
    wintypes.DWORD,
)
_user32.UpdateLayeredWindow.restype = wintypes.BOOL
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
_gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateDIBSection.argtypes = (
    wintypes.HDC,
    ctypes.POINTER(_BitmapInfo),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
)
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
_gdi32.DeleteDC.argtypes = (wintypes.HDC,)


@functools.lru_cache(maxsize=4)
def _font(scale: float):
    try:
        return ImageFont.truetype("seguisb.ttf", round(13 * scale))  # Segoe UI Semibold
    except OSError:
        return ImageFont.load_default(round(13 * scale))


@functools.lru_cache(maxsize=64)
def _words(text: str, scale: float) -> tuple[str, str, float]:
    """The label cut to fit, its Esc hint, and their width in pixels."""

    font, room = _font(scale), MAX_TEXT * scale
    if font.getlength(text) > room:
        while text and font.getlength(text + "\u2026") > room:
            text = text[:-1].rstrip()
        text += "\u2026"
    hint = "  Esc stops" if text in ESC_STOPS else ""
    return text, hint, font.getlength(text + hint)


def size_px(scale: float, text: str = "") -> tuple[int, int]:
    """The window's size in device pixels: the face alone, or with its pill."""

    height, pad = round(HEIGHT * scale), round(PAD * scale)
    wide = round((HEIGHT + 6 + 14) * scale + _words(text, scale)[2]) if text else height
    return wide + 2 * pad, height + 2 * pad


def waiting(app) -> bool:
    """Is a question of rule 2 (approve the plan, a risky control) open?"""

    lines = getattr(app, "status", None)
    return bool(lines) and str(lines[-1]).startswith(("[approve]", "[confirm_risk]"))


class Endings:
    """How the last run ended, for a moment after it: a short one says nothing."""

    SHORTEST_S, SHOWN_S = 1.5, 2.5

    def __init__(self):
        self.since = None  # when the run going on now began
        self.text, self.until = "", 0.0

    def look(self, app, now: float) -> str:
        if app.busy:
            self.until = 0.0
            if self.since is None:
                self.since = now
            return ""
        if self.since is not None:
            rows = getattr(app, "activity", None)
            if rows and now - self.since >= self.SHORTEST_S:
                self.text = ENDED.get(rows[-1].get("state"), "")
                self.until = now + self.SHOWN_S
            self.since = None
        return self.text if now < self.until else ""


def label(app, listener, *, fullscreen=False, idle=False, ended="") -> str | None:
    """What the badge says, or None to hide it. Generic state only: the
    busy label when it is one of the app's own activity names, never a goal.
    Hidden over a full-screen app, game or presentation. With ``idle`` (the
    companion_idle setting) a quiet Orbyn shows only its face: ""."""

    from ghostcursor.workspace.app import ACTIVITY_LABELS

    if fullscreen:
        return None
    if listener is not None and (
        listener.held is not None or listener.clock() < listener.armed_until
    ):
        return "Listening"
    if not app.busy:
        return ended or ("" if idle else None)
    if waiting(app):
        return WAITING
    return app.busy if app.busy in ACTIVITY_LABELS else "Working"


def placement(cursor, size, work, scale=1.0, pointer=1.0):
    """Top-left of the badge: below-right of the pointer, flipped to the other
    side of it at the right or bottom edge of the work area. ``pointer`` is
    the mouse-pointer size setting (1 = standard): a bigger arrow, further off."""

    (x, y), (width, height), (left, top, right, bottom) = cursor, size, work
    dx, dy = round(OFFSET[0] * scale * pointer), round(OFFSET[1] * scale * pointer)
    px, py = x + dx, y + dy
    if px + width > right:
        px = x - dx - width
    if py + height > bottom:
        py = y - dy - height
    return max(left, px), max(top, py)


def monitor_scale(monitor) -> float | None:
    """A monitor's display scaling (effective DPI / 96), or None if unknown."""

    x, y = ctypes.c_uint(), ctypes.c_uint()
    try:
        failed = ctypes.windll.shcore.GetDpiForMonitor(
            ctypes.c_void_p(int(monitor)), 0, ctypes.byref(x), ctypes.byref(y)
        )  # MDT_EFFECTIVE_DPI
    except (OSError, AttributeError):
        return None
    return x.value / 96 if not failed and x.value else None


def pointer_scale() -> float:
    """The Accessibility mouse-pointer size, as a multiple of the standard
    32-pixel arrow (CursorBaseSize); 1.0 when it is unset."""

    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Cursors") as key:
            base = int(winreg.QueryValueEx(key, "CursorBaseSize")[0])
    except (OSError, ValueError):
        return 1.0
    return max(1.0, base / 32)


def ease(spot, target, elapsed: float):
    """One step of the badge gliding from ``spot`` toward ``target``: it
    covers most of the gap every GLIDE seconds and lands exactly."""

    k = 1 - math.exp(-max(0.0, elapsed) / GLIDE)
    step = tuple(a + (b - a) * k for a, b in zip(spot, target))
    close = all(abs(b - a) < 0.5 for a, b in zip(step, target))
    return tuple(float(v) for v in target) if close else step


def animations_on() -> bool:
    """Windows' own "Animation effects" setting (Accessibility)."""

    on = wintypes.BOOL(True)
    ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(on), 0)
    return bool(on.value)  # SPI_GETCLIENTAREAANIMATION


def blinking(elapsed: float) -> bool:
    """The resting face blinks for 0.15 s every 5 s."""

    return elapsed % 5.0 >= 4.85


def beat(text: str, elapsed: float, moving: bool = True) -> int:
    """The animation step now: -1 is a blink. It changes at most ten times a
    second, so the timer repaints no more often than that."""

    if not text:
        return -1 if moving and blinking(elapsed) else 0
    if text in ENDED.values():
        return 0
    steps = RING_STEPS if text in RINGS else MOON_STEPS
    return int(elapsed / STEP_S) % steps if moving else 3


def gaze(eye, pointer) -> tuple[int, int]:
    """Which of eight ways the face looks to see the pointer."""

    dx, dy = pointer[0] - eye[0], pointer[1] - eye[1]
    far = math.hypot(dx, dy) or 1.0
    return round(dx / far), round(dy / far)


@functools.lru_cache(maxsize=24)
def _ball(diameter: int, skin: str) -> Image.Image:
    """A lit ball: the app's radial gradient, centred up and to the left."""

    y, x = np.mgrid[0:diameter, 0:diameter] / max(1, diameter - 1)
    away = np.hypot(x - 0.34, y - 0.24) / math.hypot(0.66, 0.76)
    stops = [tuple(bytes.fromhex(c[1:])) for c in SKINS[skin]]
    places = (0.09, 0.22, 0.56, 0.88, 1.0)
    rgb = np.stack([np.interp(away, places, [c[i] for c in stops]) for i in range(3)], -1)
    ball = Image.fromarray(rgb.round().astype(np.uint8), "RGB").convert("RGBA")
    mask = Image.new("L", ball.size, 0)
    ImageDraw.Draw(mask).ellipse((0, 0, diameter - 1, diameter - 1), fill=255)
    ball.putalpha(mask)
    return ball


def _draw_eyes(draw, cx, cy, unit, text, step, look) -> None:
    """Two eyes: open and looking, shut in a blink or when stopped, or two
    happy arcs when the work is done."""

    r = FACE * unit
    cx, cy = cx + look[0] * r * 0.17, cy + look[1] * r * 0.15
    for side in (-1, 1):
        x, w, h = cx + side * r * 0.27, r * 0.14, r * 0.27
        if text == "Done":
            draw.arc((x - w * 1.7, cy - h * 0.6, x + w * 1.7, cy + h), 185, 355, EYES, round(r * 0.15))
        elif step < 0 or text == "Stopped":
            draw.rounded_rectangle((x - w * 1.5, cy - w * 0.5, x + w * 1.5, cy + w * 0.5), w * 0.5, EYES)
        else:
            draw.ellipse((x - w, cy - h, x + w, cy + h), EYES)


def render(text: str, step=0, look=(-1, -1), flip=False, opened=OPEN_STEPS, scale=1.0) -> Image.Image:
    """One frame as an RGBA image ``size_px(scale, text)`` big. Shapes are
    drawn SMOOTH times larger and scaled down, so every curve is soft; text
    is drawn at size, so it stays sharp. ``flip`` puts the face at the right
    end, when the badge is on the left of the pointer."""

    size, pad, height = size_px(scale, text), round(PAD * scale), round(HEIGHT * scale)
    unit = scale * SMOOTH
    full = size[0] - 2 * pad
    wide = round(height + (full - height) * opened / OPEN_STEPS)
    mid = size[0] - pad - height / 2 if flip else pad + height / 2
    cx, cy = mid * SMOOTH, (pad + height / 2) * SMOOTH
    big = Image.new("RGBA", (size[0] * SMOOTH, size[1] * SMOOTH), (0, 0, 0, 0))

    def layer(paint):
        """Draw see-through shapes so they tint what is below."""

        nonlocal big
        over = Image.new("RGBA", big.size, (0, 0, 0, 0))
        paint(ImageDraw.Draw(over))
        big = Image.alpha_composite(big, over)

    if text:
        left = size[0] - pad - wide if flip else pad
        box = (left * SMOOTH, pad * SMOOTH, (left + wide) * SMOOTH - 1, (pad + height) * SMOOTH - 1)
        ImageDraw.Draw(big).rounded_rectangle(box, height * SMOOTH // 2, BG, EDGE, SMOOTH)
    skin = SKIN.get(text, "amber")
    glow = tuple(bytes.fromhex(SKINS[skin][2][1:]))
    r = FACE * unit

    def ring(draw):
        for late in (0, RING_STEPS // 2):  # two rings, half a beat apart
            t = (step + late) % RING_STEPS / RING_STEPS
            rr = r + (1 + 6 * t) * unit
            draw.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), None, glow + (round(190 * (1 - t)),), round(1.6 * unit))

    def moon(draw):
        a = 2 * math.pi * step / MOON_STEPS
        x, y = 14.2 * math.cos(a), 5.2 * math.sin(a)
        tilt = -0.42
        x, y = x * math.cos(tilt) - y * math.sin(tilt), x * math.sin(tilt) + y * math.cos(tilt)
        m = (2.1 + 0.5 * math.sin(a)) * unit  # larger when it is in front
        x, y = cx + x * unit, cy + y * unit
        draw.ellipse((x - m, y - m, x + m, y + m), (255, 240, 206, 255))

    works = bool(text) and text not in RINGS and text not in ENDED.values()
    behind = works and step >= MOON_STEPS / 2
    if text in RINGS:
        layer(ring)
    if behind:
        layer(moon)
    ball = _ball(round(2 * r), skin)
    big.alpha_composite(ball, (round(cx - r), round(cy - r)))
    layer(lambda draw: _draw_eyes(draw, cx, cy, unit, text, step, look))
    if works and not behind:
        layer(moon)
    image = big.reduce(SMOOTH)  # box average: exact mixes, no ringing
    # A soft shadow lifts it off any background.
    shade = Image.new("L", size, 0)
    shade.paste(image.getchannel("A"), (0, round(2 * scale)))
    shade = shade.filter(ImageFilter.GaussianBlur(2.5 * scale)).point(lambda a: a * 2 // 5)
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    shadow.putalpha(shade)
    image = Image.alpha_composite(shadow, image)
    if text and opened >= OPEN_STEPS:
        words, hint, width = _words(text, scale)
        over = Image.new("RGBA", size, (0, 0, 0, 0))
        draw, font = ImageDraw.Draw(over), _font(scale)
        x = pad + 14 * scale if flip else pad + height + 6 * scale
        draw.text((x, pad + height / 2), words, TEXT, font, "lm")
        if hint:
            draw.text((x + font.getlength(words), pad + height / 2), hint, HINT, font, "lm")
        image = Image.alpha_composite(image, over)
    return image


def _premultiplied(image: Image.Image) -> bytes:
    """BGRA bytes with colour premultiplied by alpha, as UpdateLayeredWindow
    wants them."""

    rgba = np.asarray(image, dtype=np.uint16)
    alpha = rgba[..., 3:4]
    bgr = (rgba[..., 2::-1] * alpha + 127) // 255
    return np.concatenate([bgr, alpha], axis=-1).astype(np.uint8).tobytes()


@functools.lru_cache(maxsize=128)
def _frame(*frame) -> tuple[tuple[int, int], bytes]:
    """render(), ready for Windows; the same few frames come round again."""

    image = render(*frame)
    return image.size, _premultiplied(image)


def _present(hwnd, size, data: bytes) -> bool:
    """Hand a premultiplied bitmap to the layered window (per-pixel alpha)."""

    width, height = size
    screen = _user32.GetDC(None)
    memory = _gdi32.CreateCompatibleDC(screen)
    info = _BitmapInfo()
    info.biSize = ctypes.sizeof(_BitmapInfo) - ctypes.sizeof(wintypes.DWORD * 3)
    info.biWidth, info.biHeight = width, -height  # top-down rows
    info.biPlanes, info.biBitCount = 1, 32
    bits = ctypes.c_void_p()
    bitmap = _gdi32.CreateDIBSection(memory, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
    try:
        if not bitmap or not bits.value:
            return False
        ctypes.memmove(bits, data, len(data))
        old = _gdi32.SelectObject(memory, bitmap)
        ok = _user32.UpdateLayeredWindow(
            hwnd,
            screen,
            None,  # keep the position follow() set
            ctypes.byref(_Size(width, height)),
            memory,
            ctypes.byref(wintypes.POINT(0, 0)),
            0,
            ctypes.byref(_Blend(0, 0, 255, AC_SRC_ALPHA)),
            ULW_ALPHA,
        )
        _gdi32.SelectObject(memory, old)
        return bool(ok)
    finally:
        if bitmap:
            _gdi32.DeleteObject(bitmap)
        _gdi32.DeleteDC(memory)
        _user32.ReleaseDC(None, screen)


class Companion:
    def __init__(self, cursor):
        global _scale
        _scale = _user32.GetDpiForSystem() / 96  # the process is dpi aware (rule 4)
        self.cursor = cursor  # () -> (x, y): the OS pointer, never a model point
        self.text: str | None = None
        self.started = time.monotonic()
        self.at = None
        self.frame = None  # what the timer last painted
        self.opened_at = 0.0  # when the pill began to open
        self.flip = False  # on the left of the pointer, near the right edge
        self.moving = animations_on()  # read once, like the pointer's size
        self.every = TIMER_MS
        self.pointer = None  # the cursor position last looked up
        self.target = None  # where the badge is gliding to
        self.arrow = pointer_scale()  # read once: a settings change needs a restart
        ensure_class(CLASS, _wnd_proc, 0)
        self.hwnd = win32gui.CreateWindowEx(
            EX_STYLE,
            CLASS,
            "Orbyn companion",
            win32con.WS_POPUP,
            0,
            0,
            *size_px(_scale),
            None,
            None,
            win32api.GetModuleHandle(None),
            None,
        )
        # Kept out of screenshots, so perception and the D179 picture never see
        # it. Where Windows refuses (before 10 2004), the badge never shows.
        self.capturable = not _user32.SetWindowDisplayAffinity(
            self.hwnd, WDA_EXCLUDEFROMCAPTURE
        )
        _windows[self.hwnd] = self

    def show(self, text: str | None) -> None:
        """Called on the UI thread each island tick."""

        if self.capturable:
            text = None  # it would appear in screen captures
        if text == self.text:
            return
        was, self.text = self.text, text
        if text and not was:
            self.opened_at = time.monotonic()
        if text is None:
            _user32.KillTimer(self.hwnd, TIMER_ID)
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        elif was is None:
            self.started = time.monotonic()
            self.at = None  # appear beside the pointer; glide only afterwards
            self.follow()
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
            self.every = TIMER_MS
            _user32.SetTimer(self.hwnd, TIMER_ID, TIMER_MS, None)
        else:  # another size: find its place again, and appear there
            self.pointer = self.at = None
            self.follow()
        win32gui.InvalidateRect(self.hwnd, None, True)

    def follow(self) -> None:
        global _scale
        resized = False
        try:
            cursor = self.cursor()
            if cursor == self.pointer and self.at is not None:
                if self.at == self.target:
                    return  # the pointer has not moved and the badge has arrived
            else:
                monitor = win32api.MonitorFromPoint(
                    cursor, win32con.MONITOR_DEFAULTTONEAREST
                )
                work = win32api.GetMonitorInfo(monitor)["Work"]
                scale = monitor_scale(monitor) or _scale  # each monitor its own
                resized = scale != _scale
                _scale = scale
                self.target = placement(
                    cursor, size_px(_scale, self.text or ""), work, _scale, self.arrow
                )
                self.flip = self.target[0] < cursor[0] - round(PAD * _scale)
                self.pointer = cursor
        except Exception:
            return  # secure desktop or no pointer: stay where it was
        now = time.monotonic()
        if self.at is None or resized:
            spot = tuple(float(v) for v in self.target)  # appear in place
        else:
            spot = ease(self.spot, self.target, now - self.moved)
        at = (round(spot[0]), round(spot[1]))
        if at != self.at or resized:
            try:  # a decoration never ends the session
                win32gui.SetWindowPos(
                    self.hwnd,
                    win32con.HWND_TOPMOST,
                    *at,
                    *size_px(_scale, self.text or ""),
                    win32con.SWP_NOACTIVATE,
                )
            except win32gui.error:
                return
            if resized:
                win32gui.InvalidateRect(self.hwnd, None, False)
        self.at, self.spot, self.moved = at, spot, now

    def look(self) -> tuple[int, int]:
        """The way to the pointer from where the face is now."""

        if self.at is None or self.pointer is None:
            return (-1, -1)
        wide = size_px(_scale, self.text or "")[0]
        inset = round((PAD + HEIGHT / 2) * _scale)
        x = self.at[0] + (wide - inset if self.flip else inset)
        return gaze((x, self.at[1] + inset), self.pointer)

    def now(self) -> tuple:
        """The frame to show now (render's arguments)."""

        at, text = time.monotonic(), self.text or ""
        opened = OPEN_STEPS
        if text and self.moving:
            opened = min(OPEN_STEPS, int((at - self.opened_at) / OPEN_S * OPEN_STEPS))
        step = beat(text, at - self.started, self.moving)
        return text, step, self.look(), self.flip, opened, _scale

    def pace(self) -> None:
        """Tick faster only while it glides."""

        every = MOVING_MS if self.at != self.target else TIMER_MS
        if every != self.every:
            self.every = every
            _user32.SetTimer(self.hwnd, TIMER_ID, every, None)

    def destroy(self) -> None:
        if win32gui.IsWindow(self.hwnd):
            win32gui.DestroyWindow(self.hwnd)


def _paint(companion) -> None:
    if companion.text is None:
        return
    _present(companion.hwnd, *_frame(*companion.now()))


def _wnd_proc(hwnd, msg, wparam, lparam):
    companion = _windows.get(hwnd)
    if msg == win32con.WM_PAINT:
        _hdc, paint = win32gui.BeginPaint(hwnd)
        win32gui.EndPaint(hwnd, paint)
        if companion is not None:
            _paint(companion)  # UpdateLayeredWindow, from WM_PAINT only (rule 4)
        return 0
    if msg == WM_DPICHANGED:
        return 0  # follow() sizes the badge for the pointer's monitor
    if msg == win32con.WM_ERASEBKGND:
        return 1  # the layered bitmap is every pixel; nothing to erase
    if msg == win32con.WM_TIMER and wparam == TIMER_ID and companion is not None:
        companion.follow()
        companion.pace()
        frame = companion.now()
        if frame != companion.frame:  # repaint only when something changes
            companion.frame = frame
            win32gui.InvalidateRect(hwnd, None, False)
        return 0
    if msg == win32con.WM_DESTROY:
        _user32.KillTimer(hwnd, TIMER_ID)
        _windows.pop(hwnd, None)
        return 0
    return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
