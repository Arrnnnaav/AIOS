"""Shipping metadata a sellable release must carry: a single version string
support/telemetry/update-check can read, and a pinned dependency manifest so a
production build is reproducible. Cheap guards against regressing either.
"""

from __future__ import annotations

import re
from pathlib import Path

import ghostcursor

ROOT = Path(__file__).resolve().parents[1]

_SEMVER = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")


def test_the_package_reports_a_semver_version():
    assert isinstance(ghostcursor.__version__, str)
    assert _SEMVER.match(ghostcursor.__version__), ghostcursor.__version__


def test_the_desktop_entry_passes_args_through():
    """orbyn_app.py (the exe entry) must forward sys.argv to main(), not hardcode
    main([]) -- that dropped --version/--help/a topic and the exe just hung."""

    src = (ROOT / "tools" / "orbyn_app.py").read_text(encoding="utf-8")
    assert "main([])" not in src, (
        "the entry hardcodes empty args -> exe ignores --version"
    )
    assert "main()" in src


def test_requirements_are_pinned_and_cover_the_runtime_deps():
    """Every runtime dep is pinned to an exact version (== ), not a floating
    range, so two builds of the same release install the same bytes."""

    text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    pins = {}
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)(?:\[[^\]]+\])?==([0-9][\w.]*)", line)
        assert m, f"unpinned or malformed requirement: {line!r}"
        pins[m.group(1).casefold()] = m.group(2)

    # The deps the overlay, UIA reads, team bundles and providers cannot run
    # without -- a dropped pin here is a broken production build. (Ollama is
    # reached over HTTP, so its Python client is not a dependency.)
    for required in ("pywin32", "pywinauto", "numpy", "cryptography", "httpx"):
        assert required.casefold() in pins, f"{required} missing from requirements.txt"


def test_quitting_never_waits_for_a_library_download(tmp_path):
    """A speech model download on a thread pool once kept Orbyn alive after
    Quit. Exit steps still run and the exit code and output still arrive."""

    import subprocess
    import sys
    import time
    from pathlib import Path

    tools = Path(__file__).resolve().parent.parent / "tools"
    code = (
        "import atexit, sys, time; from concurrent.futures import ThreadPoolExecutor\n"
        f"sys.path.insert(0, {str(tools)!r}); import orbyn_app\n"
        "atexit.register(lambda: print('exit step ran'))\n"
        "ThreadPoolExecutor().submit(time.sleep, 60)\n"
        "print('ready'); orbyn_app.leave(3)\n"
    )
    began = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=45, cwd=tmp_path)
    assert done.returncode == 3 and done.stdout.split("\n")[:2] == ["ready", "exit step ran"], done.stderr
    assert time.monotonic() - began < 40
