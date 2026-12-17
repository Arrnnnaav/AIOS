"""D006: production GhostCursor observes and guides; it never operates apps.

The hard safety boundary. The overlay shows the user where to act and must
never act for them, so the scan below is not a style check -- it is the thing
standing between a guide and an autonomous agent.

Two scans, because a call check alone is not enough. `pyautogui.click` never
appears as the name `click` if the module is aliased or the function rebound,
and a module imported for its side effects can synthesize input without any
call this file would recognise. Refusing the IMPORT closes what refusing the
call cannot: code that cannot reach the library cannot drive the mouse whatever
it names the variable.

Scope is every package under `ghostcursor/`, `devtools` included. A developer
instrument runs on a real desktop against a real application, which is exactly
where synthesizing one click would be least visible and most harmful.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "ghostcursor"

_BANNED_CALLS = {
    "SendInput",
    "SetCursorPos",
    "click_input",
    "keybd_event",
    "mouse_event",
    "send_keys",
    "type_keys",
    # UI Automation actions (D196): pressing a control without the mouse is
    # input synthesis too, and lives only in act.py.
    "GetCurrentPattern",
    "get_elem_interface",
    "invoke",
    "Invoke",
    "Toggle",
    "Select",
    "Expand",
    "Collapse",
    "AddToSelection",
    "DoDefaultAction",
    "SetValue",
}

#: Libraries whose entire purpose is synthesizing input. Importing one is the
#: violation; no call has to be found. `pywinauto` is deliberately NOT here --
#: tier 1 perception depends on it, and it is input-capable, which is why the
#: call list bans its input methods by name instead.
_BANNED_IMPORTS = {
    "pyautogui",
    "pydirectinput",
    "pynput",
    "keyboard",
    "mouse",
    "autoit",
    "win32com.client.Dispatch",
}


#: D182 (owner decision, 17 Oct 2026): Act on any application. This one
#: module performs approved steps on observed controls; nothing else may.
ACTUATOR = "harness/act.py"


def _python_files() -> list[Path]:
    return sorted(ROOT.rglob("*.py"))


def _trees():
    for path in _python_files():
        yield path, ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def banned_calls_in(tree: ast.AST) -> list[str]:
    """Every banned call name in one parsed module, with line numbers.

    Extracted so the self-check below runs THIS function over known-violating
    source rather than a copy of its logic. A self-check that reimplements the
    scan proves the copy works and says nothing about the scanner -- and since
    no file in the tree currently imports a banned library, a broken scanner
    and a clean codebase produce identical output.
    """
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        name = (
            function.attr
            if isinstance(function, ast.Attribute)
            else function.id
            if isinstance(function, ast.Name)
            else ""
        )
        if name in _BANNED_CALLS:
            found.append(f"{node.lineno}:{name}")
    return found


def banned_imports_in(tree: ast.AST, banned: set[str] | None = None) -> list[str]:
    """Every banned import in one parsed module, with line numbers.

    `banned` defaults to the core list. A signed adapter needs a different
    one -- `win32com` is its sanctioned object-model path, not a violation --
    so the scan takes the set rather than each root growing its own copy of
    this walker.
    """
    banned = _BANNED_IMPORTS if banned is None else banned
    found = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            names = [node.module] + [
                f"{node.module}.{alias.name}" for alias in node.names
            ]
        for name in names:
            if name in banned or name.split(".")[0] in banned:
                found.append(f"{node.lineno}:{name}")
    return found


def test_production_code_contains_no_input_synthesis_calls():
    violations = [
        f"{path.relative_to(ROOT)}:{hit}"
        for path, tree in _trees()
        if path.relative_to(ROOT).as_posix() != ACTUATOR
        for hit in banned_calls_in(tree)
    ]
    assert violations == [], "production input synthesis is forbidden: " + ", ".join(
        violations
    )


def test_production_code_imports_no_input_synthesis_library():
    """Refusing the import closes what refusing the call cannot.

    An aliased module or a rebound function defeats a name-based call scan
    entirely: `import pyautogui as p; p.click()` matches no banned call name.
    Code that never imports the library cannot do that under any name.
    """
    violations = [
        f"{path.relative_to(ROOT)}:{hit}"
        for path, tree in _trees()
        for hit in banned_imports_in(tree)
    ]
    assert violations == [], "importing an input-synthesis library is forbidden: " + (
        ", ".join(violations)
    )


def test_the_scan_actually_covers_the_devtools_package():
    """The scope claim, asserted rather than assumed.

    `rglob` covers `devtools` today because the package sits under
    `ghostcursor/`. That is a fact about the current layout, not a guarantee --
    moving developer instruments out of the package would drop them from this
    scan silently, and nothing else would notice. This fails if that happens.
    """
    scanned = {path.relative_to(ROOT).as_posix() for path in _python_files()}
    assert "devtools/teach_capture.py" in scanned
    assert any(name.startswith("devtools/") for name in scanned)
    assert any(name.startswith("harness/") for name in scanned)
    assert any(name.startswith("perception/") for name in scanned)


@pytest.mark.parametrize(
    "source,scan",
    [
        ("import pyautogui\npyautogui.click()\n", "import"),
        ("import pyautogui as p\np.click()\n", "import"),
        ("from pynput import mouse\n", "import"),
        ("from pynput.mouse import Controller\n", "import"),
        ("import mouse.wheel\n", "import"),
        ("from ghostcursor.x import y\ny.send_keys(1)\n", "call"),
        ("ctrl.click_input()\n", "call"),
        ("SetCursorPos(10, 10)\n", "call"),
    ],
)
def test_the_scans_detect_what_they_claim_to(source, scan):
    """Mutation-verify the scanners themselves (D018).

    Nothing under `ghostcursor/` imports a banned library, so both scans find
    nothing on a healthy tree -- which is exactly what a disabled scan finds.
    These synthetic violations are the only thing separating the two states,
    and they run the real functions, not a copy.
    """
    tree = ast.parse(source, filename="sample.py")
    detector = banned_imports_in if scan == "import" else banned_calls_in
    assert detector(tree), f"the {scan} scan missed a known violation"


def test_the_ban_lists_have_not_quietly_shrunk():
    """Pin the ban-list CONTENTS against a literal.

    The parametrized samples exercise only a few names and the actuator test
    pins only the names act.py actually calls, so silently dropping, say,
    `keybd_event` from `_BANNED_CALLS` passes every other test here. A loop over
    `_BANNED_CALLS` would not catch it either -- a dropped name leaves the loop
    with it. Only an independent literal does: removing or adding a name fails
    this and forces a deliberate, reviewed change to the safety boundary.
    """
    assert _BANNED_CALLS == {
        "SendInput",
        "SetCursorPos",
        "click_input",
        "keybd_event",
        "mouse_event",
        "send_keys",
        "type_keys",
        "GetCurrentPattern",
        "get_elem_interface",
        "invoke",
        "Invoke",
        "Toggle",
        "Select",
        "Expand",
        "Collapse",
        "AddToSelection",
        "DoDefaultAction",
        "SetValue",
    }
    assert _BANNED_IMPORTS == {
        "pyautogui",
        "pydirectinput",
        "pynput",
        "keyboard",
        "mouse",
        "autoit",
        "win32com.client.Dispatch",
    }


def test_every_banned_name_is_detected_by_the_scanner():
    """And the scanner actually catches each listed name/import on its own --
    so the list above is not a dead literal but every entry is enforced."""
    for name in _BANNED_CALLS:
        assert banned_calls_in(ast.parse(f"x.{name}()")) == [f"1:{name}"], name
        assert banned_calls_in(ast.parse(f"{name}()")) == [f"1:{name}"], name
    for mod in _BANNED_IMPORTS:
        if "." in mod:
            package, symbol = mod.rsplit(".", 1)
            source = f"from {package} import {symbol}"
        else:
            source = f"import {mod}"
        assert banned_imports_in(ast.parse(source)), mod


def test_a_clean_module_trips_neither_scan():
    """The other half: the scans must not flag ordinary code.

    Without this, "always report a violation" would pass every test above.
    """
    tree = ast.parse(
        "import json\nfrom pathlib import Path\nPath(x).read_text()\n",
        filename="clean.py",
    )
    assert banned_calls_in(tree) == []
    assert banned_imports_in(tree) == []


def test_the_actuator_is_the_only_module_that_synthesizes_input():
    """D182: the exception is one file, and it really is the one that acts."""
    users = {
        path.relative_to(ROOT).as_posix()
        for path, tree in _trees()
        if banned_calls_in(tree)
    }
    assert users == {ACTUATOR}


def test_tools_contain_no_input_synthesis():
    # tools/orbyn_app.py is the packaged app's entry point; the scans above
    # cover ghostcursor/ only, so tools/ is held to the same ban here.
    tools = sorted((ROOT.parent / "tools").rglob("*.py"))
    assert any(p.name == "orbyn_app.py" for p in tools)
    hits = [
        f"{p.name}:{hit}"
        for p in tools
        for tree in [ast.parse(p.read_text(encoding="utf-8"), filename=str(p))]
        for hit in banned_calls_in(tree) + banned_imports_in(tree)
    ]
    assert hits == [], hits


def test_no_source_file_hides_invisible_characters():
    """Zero-width, bidi-control and similar characters are written as escapes,
    never literally: invisible bytes in a filter or a string cannot be
    reviewed by eye (Trojan Source). Found in envelope._CONTROL, 17 Dec."""

    invisible = set(range(0x200B, 0x2010)) | set(range(0x202A, 0x202F)) | set(range(0x2060, 0x2065))
    invisible |= set(range(0x2066, 0x206A)) | {0xFEFF, 0x00AD, 0x180E}
    files = list(ROOT.rglob("*.py")) + [ROOT / "workspace" / "app.html"]
    found = [
        f"{path.relative_to(ROOT)}:{n}"
        for path in files
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if any(ord(c) in invisible for c in line)
    ]
    assert found == []
