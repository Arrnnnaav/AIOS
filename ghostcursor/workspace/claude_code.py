"""Claude Code, run and watched by Orbyn (D218).

One run works in one project for the person's own request. Every step comes as
a line of JSON and is noted: files changed, commands run and how they ended.
What Claude Code may not do by itself it asks here, and only the person's press
answers (rule 2). When it ends, Orbyn's own model compares the request with
that record, not only with what Claude Code says about itself.

The program is `claude -p` with JSON in and out. In that mode it runs a
project's own hooks, tool servers and Git setup without asking whether the
folder is trusted, so Orbyn asks that first, on the same card.
"""

from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import secrets
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

from ghostcursor.workspace.mcp_client import _job_for, end_tree

LIMIT_S = 3600.0  # of work, not of waiting for the person
STOP_S = 1.5  # to end by itself, so its own record of the talk stays whole
LOOK = "First read this project's own notes and last commits to see where it was left off."
_NO_WINDOW = 0x08000000
_EDITS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
_SHELLS = {"Bash", "PowerShell"}
_QUIET = {"TodoWrite", "TaskCreate", "TaskUpdate", "TaskList", "TaskGet", "ToolSearch", "AskUserQuestion", "ExitPlanMode", "EnterPlanMode"}
_TEST = re.compile(
    r"\b(?:pytest|unittest|jest|vitest|mocha|tox|nox|phpunit|rspec|ctest|playwright test|(?:npm|pnpm|yarn|bun)(?: run)? test\S*|"
    r"(?:go|cargo|dotnet|deno) test|(?:mvn|mvnw|gradle|gradlew)\b.*\b(?:test|check|verify))\b", re.I)  # fmt: skip
_FAILED = re.compile(r"\b[1-9]\d* (?:tests? )?(?:failed|failures?|failing|errors?)\b|^FAILED\b|\bnpm ERR!|test result: FAILED", re.I | re.M)
_PASSED = re.compile(
    r"\b[1-9]\d* (?:tests? )?(?:passed|passing)\b|\bPassed:\s*[1-9]|^# pass [1-9]|^OK(?: \(|$)|^ok\s+\S+\s+[\d(]|test result: ok|^BUILD SUCCESS", re.M)  # fmt: skip
_CLAIMS = re.compile(r"\b(?:all |the )?(?:\d+ )?tests?\b[^.\n]{0,40}\b(?:pass(?:es|ed|ing)?|green|succeed(?:ed)?)\b", re.I)
#: Worth a second look before Allow: it deletes, publishes or cannot be undone.
_CAREFUL = re.compile(
    r"\b(?:rm|del|rmdir|rd|erase|Remove-Item|format|mkfs|shutdown|taskkill|Stop-Process|drop (?:table|database)|truncate|deploy|publish|"
    r"push|reset --hard|clean -\w*f|checkout --|restore|--force|sudo|curl|wget|iwr|Invoke-WebRequest|Invoke-Expression|iex|reg)\b", re.I)  # fmt: skip
_ID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


# --- what Claude Code itself knows ----------------------------------------


def trusted(path: Path) -> bool:
    """Did the person trust this very folder, on Orbyn's card or in Claude
    Code? A parent does not count: a repository downloaded into it is a
    stranger's."""

    if _sessions().get(_trust_key(path)) == "yes":
        return True
    try:
        known = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8")).get("projects", {})
        want = os.path.normcase(str(path))
        return any(os.path.normcase(k.replace("/", "\\")) == want and v.get("hasTrustDialogAccepted") is True for k, v in known.items())
    except (OSError, ValueError, AttributeError):
        return False


_STORE_LOCK = threading.Lock()


def _store() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "GhostCursor" / "claude-sessions.json"


def _sessions() -> dict:
    try:
        value = json.loads(_store().read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _trust_key(path) -> str:
    return "trusted|" + os.path.normcase(str(path))


def forget_trust(path) -> None:
    _remember(_trust_key(path), "")


def session_of(path) -> str:
    """The conversation Orbyn last had with Claude Code there, or ""."""

    found = _sessions().get(os.path.normcase(str(path)), "")
    return found if isinstance(found, str) and _ID.fullmatch(found) else ""


def _remember(key, value: str) -> None:
    from ghostcursor.workspace import write_atomic

    with _STORE_LOCK:
        kept = _sessions() | {os.path.normcase(str(key)): value}
        _store().parent.mkdir(parents=True, exist_ok=True)
        write_atomic(_store(), json.dumps({k: v for k, v in kept.items() if v}))


# --- one step, in plain words ----------------------------------------------


def _name(value) -> str:
    return re.split(r"[\\/]", str(value or ""))[-1]


def step_text(tool: str, given: dict) -> str:
    if tool in _SHELLS:
        return "Ran: " + " ".join(str(given.get("command", "")).split())
    if tool in _EDITS:
        return "Changed " + _name(given.get("file_path") or given.get("notebook_path"))
    if tool == "Read":
        return "Read " + _name(given.get("file_path"))
    if tool in ("Grep", "Glob"):
        return f"Searched for {given.get('pattern', '')}"
    if tool in ("WebFetch", "WebSearch"):
        return f"Looked up {given.get('url') or given.get('query', '')}"
    if tool in ("Task", "Agent"):
        return f"Started a helper: {given.get('description', '')}"
    if tool == "Skill":
        return f"Used the skill {given.get('skill', '')}"
    return "Used " + tool.removeprefix("mcp__").replace("__", ": ").replace("_", " ")


def _visible(text: str) -> str:
    """Characters that hide or reorder others are shown by their number."""

    return "".join(c if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp") else f"<U+{ord(c):04X}>" for c in text)


def _others(given: dict, *shown: str) -> list[str]:
    """Every option of a request that its card does not show in another way."""

    return [f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in given.items() if k not in shown and v not in (None, False, "")]


_WANTS = {"Read ": "read ", "Searched ": "search ", "Looked up ": "look up ", "Started ": "start ", "Used ": "use "}


class _Trust(dict):
    """Orbyn's own question before the first run in a folder. A type of its
    own, so nothing Claude Code sends can pass for it."""


def _ask(rid: str, request: dict) -> dict:
    """A permission request as the card shows it: whole, never cut short."""

    try:
        ask = _asked(rid, request)
    except (AttributeError, TypeError):  # not in the shape known: shown raw
        ask = {"id": rid, "kind": "allow", "title": "Claude Code asks for permission", "detail": json.dumps(request, indent=1, ensure_ascii=False),
               "careful": True, "edits": False, "questions": []}  # fmt: skip
    return ask | {"title": _visible(ask["title"]), "detail": _visible(ask["detail"])}


def _asked(rid: str, request: dict) -> dict:
    tool, given = str(request.get("tool_name", "")), request.get("input") or {}
    ask = {"id": rid, "kind": "allow", "title": "", "detail": "", "careful": False, "edits": False, "questions": []}
    if isinstance(request, _Trust):
        return ask | {"kind": "trust", "title": "Is this your own project, or one you trust?",
                      "detail": "Claude Code uses a project's own settings, tools and Git setup, and those can start programs on this PC. Say no to a project you downloaded and do not know.\n\nFolder: " + str(request["folder"])}  # fmt: skip
    if tool == "AskUserQuestion":
        ask |= {"kind": "question", "title": "Claude Code asks", "questions": [
            {"question": str(q.get("question", "")), "many": q.get("multiSelect") is True,
             "options": [{"label": str(o.get("label", "")), "about": str(o.get("description", ""))} for o in q.get("options") or []]}
            for q in given.get("questions") or []]}  # fmt: skip
    elif tool == "ExitPlanMode":
        ask |= {"kind": "plan", "title": "Claude Code made a plan. Go ahead with it?", "detail": "\n".join([str(given.get("plan", "")), *_others(given, "plan")])}
    elif tool in _SHELLS:
        command = str(given.get("command", ""))
        ask |= {"title": "Claude Code wants to run a command", "detail": "\n".join([command, *_others(given, "command")]),
                "careful": bool(_CAREFUL.search(command)) or bool(given.get("dangerouslyDisableSandbox"))}  # fmt: skip
    elif tool in _EDITS:
        change = [str(given.get("file_path") or given.get("notebook_path") or "")]
        for edit in given.get("edits") or [given]:
            change += ["- " + line for line in str(edit.get("old_string") or "").splitlines()]
            for key in ("new_string", "content", "new_source"):
                change += ["+ " + line for line in str(edit.get(key) or "").splitlines()]
            change += _others(edit, "old_string", "new_string", "content", "new_source", "file_path", "notebook_path", "edits")
        if given.get("edits"):
            change += _others(given, "file_path", "notebook_path", "edits")
        ask |= {"title": f"Claude Code wants to {'write the whole of' if tool == 'Write' else 'change'} {_name(change[0])}", "detail": "\n".join(change),
                "careful": given.get("edit_mode") == "delete"}  # fmt: skip
    else:
        did = step_text(tool, given)
        verb = next((w for w in _WANTS if did.startswith(w)), "Used ")
        ask |= {"title": "Claude Code wants to " + _WANTS[verb] + did[len(verb) :],
                "detail": json.dumps(given, indent=1, ensure_ascii=False)}  # fmt: skip
    ask["edits"] = _accept_edits(request) is not None
    return ask


def _accept_edits(request: dict) -> dict | None:
    """Claude Code's own offer to stop asking about edits in this run."""

    return next((s for s in request.get("permission_suggestions") or []
                 if s.get("type") == "setMode" and s.get("mode") == "acceptEdits" and s.get("destination") == "session"), None)  # fmt: skip


# --- the run ---------------------------------------------------------------


class Run:
    """``judge(request, report, record, cancelled=)`` gives {verdict, why, next};
    ``asks(run)`` and ``ended(run)`` are called from the run's own thread."""

    def __init__(self, project: str, folder, *, judge, asks=lambda run: None, ended=lambda run: None, spawn=None, clock=time.monotonic):
        self.project, self.folder = project, folder
        self._judge, self._asks, self._ended, self._spawn, self._clock = judge, asks, ended, spawn, clock
        self._lock = threading.RLock()
        self.state = "ready"  # working | checking | done | failed | stopped
        self.request, self.report, self.saying, self.commands = "", "", "", []
        self.steps: list[dict] = []
        self.files: list[str] = []
        self.verdict: dict = {}
        self._waiting: list[tuple[str, dict]] = []  # requests only the person may answer
        self._next: list[str] = []
        self._proc = self._job = self._thread = None
        self._stopping, self._stops = False, 0
        self._idle = threading.Event()  # nothing of this run is alive any more
        self._idle.set()

    @property
    def running(self) -> bool:
        return self.state in ("working", "checking")

    @property
    def asking(self) -> dict | None:
        with self._lock:
            return _ask(*self._waiting[0]) if self._waiting else None

    def view(self) -> dict:
        with self._lock:
            return {
                "project": self.project, "state": self.state, "request": self.request,
                "steps": [{"text": s["text"][:300], "ok": s["ok"]} for s in self.steps[-40:]], "count": len(self.steps),
                "files": self.files[:40], "report": self.report[:20000],
                "saying": self.saying[-600:], "asking": self.asking, "commands": self.commands, "tests": self.tests(), **self.verdict,
            }  # fmt: skip

    # --- the person's side

    def say(self, text: str) -> bool:
        """Start, or go on in the same conversation. While it works, the words
        wait for the end of this turn (False)."""

        text = text.strip()
        if len(text) > 8000 or "\0" in text:
            raise ValueError("Say the request in one shorter message.")
        from ghostcursor.harness import act

        stops = self._stops
        act.claude_ready(self.folder)  # also for words that only join the queue
        if not self.running and not self._idle.wait(STOP_S + 5):  # what was stopped ends first
            raise ValueError("Claude Code is still stopping. Try again in a moment.")
        exe, path, env = act.claude_ready(self.folder)  # again: a switch may have changed meanwhile
        with self._lock:
            if self._stops != stops:  # Stop, Close or a privacy switch, pressed since: it wins
                raise ValueError("Stopped.")
            if self.state == "working":
                self._next.append(text)
                return False
            if not self._idle.is_set():
                raise ValueError("Orbyn is just checking what Claude Code did. Try again in a moment.")
            self._idle.clear()
            self.request, self.report, self.saying, self.verdict = text or "See where this project was left off.", "", "", {}
            self.steps, self.files, self._waiting, self._next, self._stopping = [], [], [], [], False
            self.state = "working"
        session = session_of(path)
        if text.startswith("/") or (text and session):
            first = text  # a slash command, or simply the next thing said
        elif text:
            first = f"My request: {text}\n\n{LOOK}"
        else:
            first = f"{LOOK} Tell me in a few lines, then ask me what to do next."
        self._thread = threading.Thread(target=self._work, args=(exe, path, env, session, first), daemon=True, name="claude-code")
        self._thread.start()
        return True

    def answer(self, rid: str, choice: str, answers: dict | None = None, text: str = "") -> None:
        """The person's press on the card for the request RID, and no other."""

        with self._lock:
            found = next((r for r in self._waiting if r[0] == rid), None)
            if found is None:
                raise ValueError("Claude Code no longer waits for that.")
            request = found[1]
            given = request.get("input") or {}
            if isinstance(request, _Trust):
                if choice == "allow":
                    _remember(_trust_key(request["folder"]), "yes")
                elif choice != "deny":
                    raise ValueError("Press Yes or No.")
                else:
                    self._stopping, self.state = True, "stopped"
                self._waiting.remove(found)
                return
            if choice == "deny":
                reply = {"behavior": "deny", "message": "The person said no." + (f" They say: {text}" if text else "")}
            elif request.get("tool_name") == "AskUserQuestion":
                asked = [str(q.get("question", "")) for q in given.get("questions") or []]
                if text and not answers and len(asked) == 1:
                    answers = {q: text for q in asked}
                if choice != "answer" or not answers or any(not isinstance(answers.get(q), str) or not answers[q].strip() for q in asked):
                    raise ValueError("Answer each question first.")
                reply = {"behavior": "allow", "updatedInput": {**given, "answers": {q: answers[q] for q in asked}}}
            elif choice == "allow":
                reply = {"behavior": "allow", "updatedInput": given}
            elif choice == "edits" and (offer := _accept_edits(request)):
                reply = {"behavior": "allow", "updatedInput": given, "updatedPermissions": [offer]}
            else:
                raise ValueError("Press Allow or Don't allow.")
            self._waiting.remove(found)
        self._reply(rid, reply)
        if self.asking:
            self._asks(self)

    def stop(self) -> None:
        """At once for the person; the program gets a moment to end by itself."""

        with self._lock:
            self._stops += 1
            if self._idle.is_set():
                return
            again, self._stopping, self.state = self._stopping, True, "stopped"
            self._waiting, self._next = [], []
            proc, job = self._proc, self._job
        if again:
            return self._end(proc, job)
        self._send({"type": "control_request", "request_id": "orbyn-stop", "request": {"subtype": "interrupt"}}, wait=False)
        timer = threading.Timer(STOP_S, self._end, (proc, job))  # this one, never a later one
        timer.daemon = True
        timer.start()

    def close(self) -> None:
        with self._lock:
            self._stops += 1
            self._stopping = True
            if self.running:
                self.state = "stopped"
            self._waiting, self._next = [], []
            proc, job = self._proc, self._job
        self._end(proc, job)

    # --- the program's side

    @staticmethod
    def _end(proc, job) -> None:
        if job is not None:
            job.Close()  # ends it and everything it started
        if proc is not None:
            end_tree(proc)

    def _send(self, message: dict, *, wait: bool = True) -> None:
        proc = self._proc

        def write():
            try:
                proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
                proc.stdin.flush()
            except (OSError, ValueError, AttributeError):
                pass  # it has ended: the reader sees that

        writer = threading.Thread(target=write, daemon=True, name="claude-write")
        writer.start()
        if wait:
            writer.join(5)

    def _reply(self, rid: str, response: dict) -> None:
        self._send({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": response}})

    def _work(self, exe, path, env, session, first) -> None:
        try:
            self._ask_trust(path)
            result = self._talk(exe, path, env, session, first)
            if result is None and session and not self.steps and not self._stopping:
                _remember(path, "")  # that conversation is gone: start a new one
                result = self._talk(exe, path, env, "", first)
        except Exception as exc:  # noqa: BLE001 - said on the card, never a dead thread
            result = {"is_error": True, "result": f"Orbyn lost touch with Claude Code ({type(exc).__name__})."}
        with contextlib.suppress(Exception):  # it ends by itself, its own record whole
            if not self._stopping:
                self._proc.stdin.close()
                self._proc.wait(3)
        with contextlib.suppress(Exception):
            self._end(self._proc, self._job)
        with self._lock:
            self._waiting = []
            if self._stopping:
                self.verdict = {"verdict": "stopped", "why": "You stopped it. What it had already changed is still there.", "next": "Go on where you stopped."}
            elif result is None or result.get("is_error") is True:
                self.report = str((result or {}).get("result") or "Claude Code ended without an answer.")
                self.verdict, self.state = {"verdict": "failed", "why": self.report[:600], "next": ""}, "failed"
            else:
                self.report, self.state = str(result.get("result") or ""), "checking"
        if self.state == "checking":
            verdict = self._judged()
            with self._lock:
                self.verdict = verdict
                self.state = "stopped" if self._stopping else "done"
        try:
            self._ended(self)
        finally:
            self._proc = self._job = None
            self._idle.set()

    def _ask_trust(self, path) -> None:
        if trusted(path):
            return
        with self._lock:
            if self._stopping:
                return
            self._waiting.append((secrets.token_hex(8), _Trust(folder=path)))
        self._asks(self)
        while self.asking and not self._stopping:
            time.sleep(0.05)

    def _talk(self, exe, path, env, session, first) -> dict | None:
        """One program, until it has answered everything the person said."""

        command = [exe, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
                   "--permission-prompt-tool", "stdio", "--permission-mode", "manual"]  # fmt: skip
        if session:
            command += ["--resume", session]
        with self._lock:
            if self._stopping or not trusted(path):
                return None
            self._proc = proc = (self._spawn or subprocess.Popen)(command, cwd=str(path), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)  # fmt: skip
            self._job = _job_for(proc)
        lines: queue.Queue = queue.Queue()

        def read():
            for raw in proc.stdout:
                lines.put(raw)
            lines.put(None)

        threading.Thread(target=read, daemon=True, name="claude-read").start()
        self._user(first)
        left, before = LIMIT_S, self._clock()
        while True:
            now = self._clock()
            if not self._waiting:
                left -= now - before
            before = now
            if left <= 0:
                return {"is_error": True, "result": "Orbyn stopped it after an hour of work. Say “go on” to continue."}
            try:
                raw = lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if raw is None:
                return None
            try:
                event = json.loads(raw)
            except ValueError:
                continue
            result = self._event(event, path) if isinstance(event, dict) else None
            if result is not None:
                with self._lock:
                    more = self._next.pop(0) if self._next and not self._stopping else ""
                    if not more and not self._stopping:
                        self.state = "checking"  # from here no more words are taken
                    if more:
                        self.request += f"\nThen: {more}"
                if not more:
                    return result
                self._user(more)

    def _user(self, text: str) -> None:
        self._send({"type": "user", "message": {"role": "user", "content": text}})

    def _event(self, event: dict, path) -> dict | None:
        kind = event.get("type")
        if kind == "result":
            return event
        if kind == "system" and event.get("subtype") == "init":
            self.commands = [str(c) for c in event.get("slash_commands") or []][:300]
            if _ID.fullmatch(str(event.get("session_id", ""))):
                _remember(path, event["session_id"])
        elif kind == "control_request":
            request = event.get("request") or {}
            rid = str(event.get("request_id", ""))
            if request.get("subtype") != "can_use_tool":
                self._send({"type": "control_response", "response": {"subtype": "error", "request_id": rid, "error": "not supported"}})
            elif not self._stopping:
                with self._lock:
                    self._waiting.append((rid, request))
                    first = len(self._waiting) == 1
                if first:
                    self._asks(self)
        elif kind == "control_cancel_request":
            with self._lock:
                self._waiting = [r for r in self._waiting if r[0] != event.get("request_id")]
        elif kind in ("assistant", "user"):
            content = (event.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                self._block(block)
        return None

    def _block(self, block: dict) -> None:
        with self._lock:
            if block.get("type") == "text" and str(block.get("text", "")).strip():
                self.saying = str(block["text"]).strip()
            elif block.get("type") == "tool_use" and block.get("name") not in _QUIET:
                tool, given = str(block.get("name", "")), block.get("input") or {}
                self.steps.append({"id": block.get("id"), "tool": tool, "text": step_text(tool, given), "ok": None, "tail": "",
                                   "file": str(given.get("file_path") or given.get("notebook_path") or "") if tool in _EDITS else ""})  # fmt: skip
            elif block.get("type") == "tool_result":
                step = next((s for s in self.steps if s["id"] == block.get("tool_use_id")), None)
                if step is None:
                    return
                text = block.get("content")
                if isinstance(text, list):
                    text = "\n".join(str(b.get("text", "")) for b in text if isinstance(b, dict))
                step["tail"] = str(text or "").strip()[-700:]
                if step["tool"] in _SHELLS and "running in background" in step["tail"].lower():
                    return  # started, not ended: how it went is not known
                step["ok"] = block.get("is_error") is not True and not (_is_test(step) and _FAILED.search(step["tail"]))
                if step["file"] and step["ok"] and _name(step["file"]) not in self.files:
                    self.files.append(_name(step["file"]))

    # --- judging it

    def tests(self) -> str:
        """The last test run seen: "passed", "failed", or "" when none was
        seen to end or its output does not say that it passed."""

        last = next((s for s in reversed(self.steps) if _is_test(s)), None)
        if last is None or last["ok"] is None:
            return ""
        return "failed" if not last["ok"] else "passed" if _PASSED.search(last["tail"]) else ""

    def record(self) -> str:
        """What it really did, for the judge."""

        lines = [f"Files changed: {', '.join(self.files) or 'none'}", f"Last test run seen: {self.tests() or 'none'}", "Steps:"]
        for step in self.steps[-60:]:
            how = {None: "no result", True: "ok", False: "FAILED or refused"}[step["ok"]]
            lines.append(f"- {step['text'][:300]} [{how}]")
            if step["tail"] and (step["tool"] in _SHELLS or step["ok"] is False):
                lines.append("    " + step["tail"][-400:].replace("\n", "\n    "))
        return "\n".join(lines)

    def _judged(self) -> dict:
        try:
            verdict = dict(self._judge(self.request, self.report, self.record(), cancelled=lambda: self._stopping))
        except Exception:  # noqa: BLE001 - no model: the facts still stand
            verdict = {"verdict": "unclear", "why": "Orbyn's own model did not answer, so read what it did yourself.", "next": ""}
        # What was seen outranks any model's opinion.
        if self.tests() == "failed" and verdict["verdict"] == "done":
            verdict |= {"verdict": "partly", "why": "The last test run failed. " + verdict["why"], "next": verdict["next"] or "The last test run failed. Fix that and run the tests again."}
        elif self.tests() != "passed" and _CLAIMS.search(self.report) and verdict["verdict"] == "done":
            verdict |= {"verdict": "unclear", "why": "It says tests pass, but Orbyn saw no test run that passed. " + verdict["why"], "next": verdict["next"] or "Run the tests and show me the result."}
        return verdict

    def summary(self) -> str:
        """For the chat, so that "what did Claude Code do?" has an answer."""

        head = {"done": "It looks done.", "partly": "Only partly done.", "not_done": "Not done yet.", "unclear": "Orbyn cannot tell whether it is done.",
                "failed": "It did not work.", "stopped": "Stopped."}[self.verdict.get("verdict", "unclear")]  # fmt: skip
        lines = [f"Claude Code in {self.project}: {head} {self.verdict.get('why', '')}".strip()]
        if self.files:
            lines.append(f"Changed: {', '.join(self.files[:12])}" + (f" and {len(self.files) - 12} more" if len(self.files) > 12 else ""))
        if self.tests():
            lines.append(f"Last test run: {self.tests()}")
        if self.state == "done" and self.report:
            lines.append("It says: " + self.report[:3000])
        return "\n".join(lines)


def _is_test(step: dict) -> bool:
    return step["tool"] in _SHELLS and bool(_TEST.search(step["text"]))
