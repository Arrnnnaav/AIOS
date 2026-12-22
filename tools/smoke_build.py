"""Smoke-test the packaged Orbyn build (dist/Orbyn/Orbyn.exe).

Starts the exe with a throwaway data folder (so the person's own Brain,
settings and running Orbyn are untouched), then checks what only the frozen
build can get wrong: that it starts, shows its bar, serves the page, and that
the bundled modules behind a few actions import and run. Quits it at the end.

    py -3.12 tools\\smoke_build.py [path\\to\\Orbyn.exe]

Exit code 0 when every check passes. Not a test lane: it opens a real window,
so run it alone (CLAUDE.md rule 8).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def call(url: str, action: str, body: dict | None = None):
    parts = urllib.parse.urlparse(url)
    token = urllib.parse.parse_qs(parts.query)["t"][0]
    request = urllib.request.Request(
        f"http://{parts.netloc}/api/{action}",
        data=json.dumps(body or {}).encode("utf-8"),
        headers={"X-Orbyn-Token": token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def main(argv: list[str]) -> int:
    exe = Path(argv[0]) if argv else ROOT / "dist" / "Orbyn" / "Orbyn.exe"
    if not exe.is_file():
        print(f"no build at {exe}; run tools\\build_orbyn.ps1 first")
        return 2
    failed = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}  {detail}")
        if not ok:
            failed.append(name)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as data:
        # Only throwaway data: ORBYN_* can point a store at the person's own.
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("ORBYN_")}
        env.update(LOCALAPPDATA=data, USERPROFILE=data)
        process = subprocess.Popen([str(exe), "smoke"], env=env, cwd=data)
        lock = Path(data) / "GhostCursor" / "app.lock"
        url = ""
        try:
            until = time.monotonic() + 60
            while time.monotonic() < until and process.poll() is None:
                if lock.is_file() and (url := lock.read_text(encoding="utf-8").strip()):
                    break
                time.sleep(0.25)
            check("starts and writes its lock", bool(url), f"exit={process.poll()}")
            if not url:
                return 1

            import win32gui
            import win32process

            bars = []

            def see(hwnd, _):
                if win32gui.GetClassName(hwnd) == "OrbynWorkspaceIsland":
                    if win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid:
                        bars.append(hwnd)

            until = time.monotonic() + 15
            while not bars and time.monotonic() < until:
                win32gui.EnumWindows(see, None)
                time.sleep(0.25)
            check("the bar window exists", bool(bars))
            if bars:
                left, top, right, bottom = win32gui.GetWindowRect(bars[0])
                # At rest the bar is the tucked pill at the top edge (it opens on hover).
                check("the bar rests as a pill", right - left > 60 and 0 < bottom - top < 20)

            with urllib.request.urlopen(url, timeout=20) as response:
                page = response.read().decode("utf-8")
            check(
                "serves the page", "<title>Orbyn</title>" in page, f"{len(page)} bytes"
            )
            bare = url.split("?")[0] + "api/state"
            try:
                urllib.request.urlopen(
                    urllib.request.Request(bare, data=b"{}"), timeout=20
                )
                refused = False
            except urllib.error.HTTPError as error:
                refused = error.code == 403
            check("refuses a call without the token", refused)

            status, state = call(url, "state")
            check("state", status == 200 and "busy" in state, f"{status}")
            status, doctor = call(url, "doctor")
            check("readiness checks run", status == 200 and bool(doctor.get("checks")))
            status, _ = call(url, "stats")
            check("stats", status == 200, f"{status}")
            # The Company Brain store: sqlite + FTS5 and the secret scrub, frozen.
            status, added = call(
                url, "know_add", {"text": "smoke fact; key sk-proj-" + "a" * 40}
            )
            check("Company Brain accepts a fact", status == 200, f"{status} {added}")
            status, facts = call(url, "know_list")
            texts = [f["text"] for f in facts.get("facts", [])]
            check(
                "and scrubs a pasted key",
                texts == ["smoke fact; key [KEY_1]"],
                str(texts),
            )
            status, told = call(url, "brain", {"verb": "pause"})
            check("Personal Brain answers", status == 200, f"{status} {told}")
            import base64
            import io
            import zipfile

            made = io.BytesIO()
            with zipfile.ZipFile(made, "w") as package:
                package.writestr(
                    "word/document.xml",
                    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                    "<w:p><w:r><w:t>smoke words</w:t></w:r></w:p></w:document>",
                )
            status, read = call(
                url, "file_text",
                {"name": "a.docx", "data": base64.b64encode(made.getvalue()).decode()},
            )
            check("reads a Word file", read.get("material") == "smoke words", f"{status} {read}")
            from pypdf import PdfWriter

            blank, writer = io.BytesIO(), PdfWriter()
            writer.add_blank_page(100, 100)
            writer.write(blank)
            status, read = call(
                url, "file_text",
                {"name": "a.pdf", "data": base64.b64encode(blank.getvalue()).decode()},
            )
            check("opens a PDF", "no readable text" in str(read), f"{status} {read}")
            from PIL import Image, ImageDraw, ImageFilter, ImageFont

            page, photo = Image.new("RGB", (900, 200), "white"), io.BytesIO()
            ImageDraw.Draw(page).text((60, 60), "Corner Store", "black", ImageFont.truetype("arial.ttf", 48))
            page.save(photo, "PNG")
            status, read = call(
                url, "file_text",
                {"name": "a.png", "data": base64.b64encode(photo.getvalue()).decode()},
            )
            check("reads a scan", "Corner" in str(read.get("material")), f"{status} {read}")
            # Only the bundled model reads this turned-grey, blurred line;
            # Windows, the fallback, would hide that the model is missing.
            from ghostcursor.workspace import documents

            hard, photo = Image.effect_noise((1240, 300), 70).convert("RGB"), io.BytesIO()
            words = Image.new("RGB", hard.size, "white")
            ImageDraw.Draw(words).text((90, 100), "Payment within 30 days to 7730 1946", (25, 25, 25), ImageFont.truetype("times.ttf", 30))
            hard = Image.blend(words.filter(ImageFilter.GaussianBlur(1.6)), hard, 0.35)
            hard.save(photo, "PNG")
            by_windows = documents._read_with_windows([hard])[0]
            status, read = call(
                url, "file_text",
                {"name": "b.png", "data": base64.b64encode(photo.getvalue()).decode()},
            )
            check(
                "with the bundled reading model",
                "Payment within 30 days" in str(read.get("material")) and "Payment within 30 days" not in by_windows,
                f"{status} {read} windows={by_windows!r}",
            )
            status, made_case = call(url, "case_new", {"kind": "permit", "title": "smoke"})
            check("starts a case", status == 200 and bool(made_case.get("case")), f"{status}")
            parts = {c["name"]: c["ready"] for c in doctor.get("checks", [])}
            check("browser control is bundled", parts.get("browser control") is True)
            print(f"[INFO] voice bundled: {parts.get('voice (Whisper)')}")
            # Modules imported only inside functions (Dec 2026): a frozen build
            # that missed one fails here, not in front of a person.
            check("Ideas for you is in the state", "for_you" in state)
            status, log = call(url, "audit_recent")
            check("What Orbyn did reads the log", status == 200 and "entries" in log, f"{status}")
            status, plan = call(url, "web_task_describe", {"url": "example.org", "goal": "read the title"})
            check("a web task can be described", status == 200 and bool(plan.get("code")), f"{status}")
            status, _ = call(url, "nonsense")
            check("an unknown action is a plain 400", status == 400, f"{status}")
        finally:
            if url and process.poll() is None:
                try:
                    call(url, "quit")
                except Exception:
                    pass
            try:
                process.wait(timeout=15)
                check("quits when asked", True, f"exit={process.returncode}")
            except subprocess.TimeoutExpired:
                process.kill()
                check("quits when asked", False, "had to be killed")
        # The same exe as a read-only MCP server for another agent (stdio).
        try:
            agent = subprocess.run(
                [str(exe), "--agent-server"],
                input='{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
                '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"recall","arguments":{"query":"smoke"}}}\n',
                capture_output=True, text=True, encoding="utf-8", timeout=60, env=env, cwd=data,
            )
            replies = [json.loads(x) for x in agent.stdout.splitlines()]
            check(
                "answers another agent over stdio",
                len(replies) == 2 and len(replies[0]["result"]["tools"]) == 5,
                agent.stdout[:200] + agent.stderr[-200:],
            )
            check(
                "and shares nothing while agent access is off",
                replies[1]["result"]["isError"] is True
                and "smoke fact" not in agent.stdout,
            )
        except Exception as exc:
            check("answers another agent over stdio", False, repr(exc))
        crashes = list(Path(data).rglob("crash*"))
        check("left no crash report", not crashes, str([c.name for c in crashes]))
    print("FAILED: " + ", ".join(failed) if failed else "all checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
