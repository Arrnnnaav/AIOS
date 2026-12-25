# -*- mode: python ; coding: utf-8 -*-
# Packaged Orbyn desktop app. Build with tools/build_orbyn.ps1 (or
#   py -3.12 -m PyInstaller tools/orbyn.spec --noconfirm
# from the repo root). Produces dist/Orbyn/Orbyn.exe (onedir, windowed).
import os

from PyInstaller.utils.hooks import collect_all

# Relative paths in a .spec resolve against the spec's own directory (tools/),
# not the repo root, so anchor everything to the repo root explicitly.
_ROOT = os.path.dirname(SPECPATH)  # SPECPATH = <repo>/tools ; _ROOT = <repo>

# The HTML page app.py reads from its own folder must ship beside the module.
datas = [(os.path.join(_ROOT, "ghostcursor", "workspace", "app.html"), "ghostcursor/workspace")]
datas += [(os.path.join(_ROOT, "ghostcursor", "workspace", "skills"), "ghostcursor/workspace/skills")]
binaries = []
# pywin32 / UIA and the local Whisper stack are imported dynamically.
hiddenimports = [
    "win32clipboard", "win32gui", "win32process", "win32api", "win32con",
    "comtypes.gen.UIAutomationClient", "win32timezone",
    "websocket",  # browser control (websocket-client, imported lazily)
    "pypdf",  # Ask a link reads a PDF on this computer
]

# Reads scans (documents.py): its models and settings are data files. Its other
# engines are never used; torch alone would add gigabytes.
_d, _b, _h = collect_all("rapidocr")
datas += _d; binaries += _b; hiddenimports += _h
_OCR_EXCLUDES = ["torch", "torchvision", "paddle", "openvino", "tensorrt", "MNN"]

# Voice (faster_whisper/ctranslate2) is an OPTIONAL extra (requirements-voice.txt)
# and is imported lazily by /voice and /dictate. Bundling it drags in a broken
# tensorflow hook ("Failed to read tensorflow.__version__") that fails the build,
# so the packaged app ships core-only; install the voice extras into the running
# Python to use voice. Build with ORBYN_BUNDLE_VOICE=1 to attempt bundling it.
if os.environ.get("ORBYN_BUNDLE_VOICE") == "1":
    for pkg in ("faster_whisper", "ctranslate2", "sounddevice", "_sounddevice_data", "sherpa_onnx"):
        d, b, h = collect_all(pkg)
        datas += d; binaries += b; hiddenimports += h
    # Never used by Orbyn; their hooks break or bloat the build.
    _VOICE_EXCLUDES = ["tensorflow", "torch", "transformers"]
else:
    _VOICE_EXCLUDES = ["faster_whisper", "ctranslate2", "tensorflow"]


a = Analysis(
    [os.path.join(_ROOT, "tools", "orbyn_app.py")],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", *_VOICE_EXCLUDES, *_OCR_EXCLUDES],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name="Orbyn",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,  # windowed: no console, it is a desktop app
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe, a.binaries, a.datas,
    strip=False, upx=True, upx_exclude=[], name="Orbyn",
)
