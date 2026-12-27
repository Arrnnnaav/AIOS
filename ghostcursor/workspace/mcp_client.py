"""Tools from other apps: a Model Context Protocol client (D197).

The person adds a tool server by its command line (the same line Claude
Code, Codex or OpenCode use), lists its tools, and runs one with arguments
they see first. Orbyn is already a server for other agents
(``agent_server.py``); this is the other direction.

Rule 6. A server is another program that may send what it gets anywhere, so
a call is egress: refused at MaxEgress "local" and while "keep everything on
this computer" is on, and when the organisation's provider list leaves out
"mcp". Only the person starts a call: no model chooses a server, a tool or
the arguments, and nothing calls a tool by itself. Orbyn's own keys are kept
out of the server's environment. What a tool returns is outside text: shown
as text, capped, and sent to a model only through the tainted channel (the
caller's ``ws.ask``). Each call leaves a content-free audit line.

ponytail: stdio servers, tools only; no HTTP transport, resources, prompts,
sampling or model-proposed calls. Add them when a real server needs one.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from ghostcursor.workspace import write_atomic

#: How long one server may take to start, list or answer a call.
TIMEOUT_S = 30.0
#: Characters of a tool's answer kept; the rest is cut and says so.
MAX_RESULT = 20_000
#: Most servers a person keeps.
MAX_SERVERS = 20
PROTOCOL = "2025-06-18"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,39}")


def _path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "GhostCursor" / "mcp-servers.json"


def servers() -> list[dict]:
    """The servers the person added: [{"name", "command": [...]}]."""

    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [
        s for s in data if isinstance(s, dict) and isinstance(s.get("name"), str)
        and isinstance(s.get("command"), list) and all(isinstance(a, str) for a in s["command"])
    ][:MAX_SERVERS] if isinstance(data, list) else []


def _split(command: str) -> list[str]:
    """A command line cut up by Windows' own rules (--root="C:\\My Docs" is
    one argument), so it means what it means in a terminal."""

    if not command:  # Windows would answer with this program's own path
        return []
    import ctypes

    count = ctypes.c_int()
    split = ctypes.windll.shell32.CommandLineToArgvW
    split.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
    split.restype = ctypes.POINTER(ctypes.c_wchar_p)
    found = split(command, ctypes.byref(count))
    if not found:
        raise ValueError("that command cannot be read")
    try:
        return [found[i] for i in range(count.value)]
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(found)


def add_server(name: str, command: str) -> None:
    name = " ".join(str(name).split())
    if not _NAME.fullmatch(name):
        raise ValueError("give the tool server a short name (letters, digits, spaces)")
    args = _split(str(command).strip())
    if not args:
        raise ValueError("give the command that starts the tool server")
    kept = [s for s in servers() if s["name"] != name]
    if len(kept) >= MAX_SERVERS:
        raise ValueError(f"Orbyn keeps at most {MAX_SERVERS} tool servers")
    _path().parent.mkdir(parents=True, exist_ok=True)
    write_atomic(_path(), json.dumps(kept + [{"name": name, "command": args}], indent=1))


def remove_server(name: str) -> bool:
    kept = [s for s in servers() if s["name"] != name]
    if len(kept) == len(servers()):
        return False
    write_atomic(_path(), json.dumps(kept, indent=1))
    return True


def why_not() -> str:
    """Why no tool may be called now, or ""."""

    from ghostcursor import policy

    if policy.max_egress() <= policy.LOCAL:
        return policy.why_offline("tools from other apps")
    if not policy.allows("mcp"):
        return "your organisation does not allow tools from other apps"
    return ""


#: The only variables a tool server gets: enough for Windows, Node and
#: Python to start, and nothing that names a key or a token (review of D197:
#: a deny-list let the person's other keys, OPENAI_API_KEY and the like, through).
_KEEP_ENV = frozenset(
    "SYSTEMROOT WINDIR PATH PATHEXT TEMP TMP USERPROFILE APPDATA LOCALAPPDATA "
    "HOMEDRIVE HOMEPATH USERNAME USERDOMAIN COMSPEC PROGRAMFILES PROGRAMFILES(X86) "
    "PROGRAMW6432 PROGRAMDATA COMMONPROGRAMFILES NUMBER_OF_PROCESSORS "
    "PROCESSOR_ARCHITECTURE OS PUBLIC ALLUSERSPROFILE SYSTEMDRIVE".split()
)


def _workdir() -> Path:
    """Where tool servers start: a folder of Orbyn's own."""

    return Path(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()) / "GhostCursor" / "tool-servers"


def _environment() -> dict:
    """A minimal environment: no Orbyn setting and no one's keys."""

    return {k: v for k, v in os.environ.items() if k.upper() in _KEEP_ENV}


def _job_for(proc):
    """A Windows job that ends everything in it when Stop, a time-out or
    Orbyn's own end closes it: also a child whose own parent has gone, which
    taskkill /T no longer finds. ponytail: a child started in the instant
    before the job is set is outside it; a suspended start would close that."""

    handle = getattr(proc, "_handle", None)
    if handle is None:  # a test's stand-in
        return None
    try:
        import win32job

        job = win32job.CreateJobObject(None, "")
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        win32job.AssignProcessToJobObject(job, int(handle))
        return job
    except Exception:  # noqa: BLE001 - taskkill below still ends the tree
        return None


def end_tree(proc) -> None:
    """End PROC and the children Windows still knows as its own."""

    if proc.poll() is None:  # still running, so the PID is still ours
        try:
            subprocess.run(
                [os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "taskkill.exe"),
                 "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=5, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError):
            pass
        proc.kill()


class _Server:
    """One running stdio server, spoken to one JSON-RPC line at a time."""

    def __init__(
        self, command: list[str], *, timeout: float = TIMEOUT_S, spawn=subprocess.Popen,
        cancelled=lambda: False,
    ):
        import shutil

        self.timeout, self.cancelled = timeout, cancelled
        # npx and uvx are .cmd shims: found only through PATHEXT, not by Popen.
        # Only an absolute program path ever runs: shutil.which on Windows may
        # answer from the current folder (.\\npx.CMD), and a relative path
        # resolves there too, where a planted program could wait (review of
        # da37964). A full path is used as given; a bare name only from PATH.
        program = command[0]
        if os.path.isabs(program) and not os.path.splitdrive(program)[0]:  # \x.cmd: the current drive's root
            raise ValueError(f"give the full path of {program!r}, with its drive")
        if os.path.isabs(program):
            found = shutil.which(program)
        elif os.path.dirname(program):
            raise ValueError(f"give the full path of {program!r}, not a relative one")
        else:
            entries = [p for p in os.environ.get("PATH", "").split(os.pathsep) if os.path.isabs(p)]
            found = shutil.which(program, path=os.pathsep.join(entries)) if entries else None
        if not found or not os.path.isabs(found):
            raise ValueError(f"can't find {program!r} on this PC; install it, or give its full path")
        if found.lower().endswith((".cmd", ".bat")) and any(
            ch in arg for arg in command[1:] for ch in '&|<>^%"'
        ):  # cmd.exe would read these in the arguments (BatBadBut)
            raise ValueError("a .cmd or .bat tool server cannot take & | < > ^ % or quotes in its arguments")
        command = [found, *command[1:]]
        # A fixed folder, never Orbyn's current one: npx looks for node_modules
        # and cmd.exe for bare names there first (review of cd8cfb8).
        workdir = _workdir()
        workdir.mkdir(parents=True, exist_ok=True)
        self.proc = spawn(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=_environment(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cwd=str(workdir),
        )
        self.job = _job_for(self.proc)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True, name="mcp-read").start()
        self.next_id = 0

    def _kill(self) -> None:
        """End the server and what it started: behind npx.cmd, ``proc`` is
        only cmd.exe and the tool itself is its child."""

        end_tree(self.proc)
        self._end_job()

    def _end_job(self, *, kill: bool = True) -> None:
        if self.job is None:
            return
        if not kill:  # it ended well: a page it opened for the person stays
            import win32job

            kind = win32job.JobObjectExtendedLimitInformation
            limits = win32job.QueryInformationJobObject(self.job, kind)
            limits["BasicLimitInformation"]["LimitFlags"] &= ~win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            win32job.SetInformationJobObject(self.job, kind, limits)
        self.job.Close()
        self.job = None

    def _read(self) -> None:
        for raw in self.proc.stdout:
            self.lines.put(raw)
        self.lines.put(None)

    def _send(self, message: dict) -> None:
        """Write one line, but never wait on a server that stopped reading."""

        def write():
            self.proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            self.proc.stdin.flush()

        writer = threading.Thread(target=write, daemon=True, name="mcp-write")
        writer.start()
        writer.join(self.timeout)
        if writer.is_alive():
            self._kill()
            raise TimeoutError("the tool server stopped reading")

    def request(self, method: str, params: dict) -> dict:
        self.next_id += 1
        mine = self.next_id
        self._send({"jsonrpc": "2.0", "id": mine, "method": method, "params": params})
        deadline = time.monotonic() + self.timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError("the tool server did not answer in time")
            if self.cancelled():  # Stop frees the worker at once
                self._kill()
                raise ConnectionError("stopped")
            try:
                raw = self.lines.get(timeout=min(left, 0.25))
            except queue.Empty:
                continue
            if raw is None:
                raise ConnectionError("the tool server stopped")
            try:
                message = json.loads(raw)
            except ValueError:
                continue  # a log line on stdout: not ours
            if not isinstance(message, dict) or "method" in message or message.get("id") != mine:
                continue  # a notification or a request to us (ids are per side): never answered
            if "error" in message:
                error = message["error"] if isinstance(message["error"], dict) else {}
                raise RuntimeError(f"the tool said: {str(error.get('message', 'error'))[:300]}")
            result = message.get("result")
            return result if isinstance(result, dict) else {}

    def start(self) -> None:
        self.request("initialize", {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "orbyn", "version": "1"},
        })
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(2)
        except subprocess.TimeoutExpired:
            self._kill()
            try:
                self.proc.wait(2)
            except subprocess.TimeoutExpired:
                pass  # ponytail: a server that ignores kill is left to Windows
        self._end_job(kill=False)  # (after a _kill it is gone already)


def _with_server(name: str, job, *, spawn=subprocess.Popen, cancelled=lambda: False):
    reason = why_not()
    if reason:
        raise PermissionError(reason)
    found = next((s for s in servers() if s["name"] == name), None)
    if found is None:
        raise ValueError(f"no tool server called {name!r}")
    try:
        server = _Server(found["command"], spawn=spawn, cancelled=cancelled)
    except OSError as exc:
        raise ValueError("the tool server could not start; check its command") from exc
    try:
        server.start()
        return job(server)
    except (TimeoutError, ConnectionError):
        server._kill()  # it hangs or broke off: nothing it started stays behind
        raise
    finally:
        server.close()


def list_tools(name: str, *, spawn=subprocess.Popen, cancelled=lambda: False) -> list[dict]:
    """[{"name", "description", "arguments": [names]}] of one server."""

    def job(server):
        tools = server.request("tools/list", {}).get("tools", [])
        out = []
        for tool in tools if isinstance(tools, list) else []:
            if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
                continue
            schema = tool.get("inputSchema") if isinstance(tool.get("inputSchema"), dict) else {}
            props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
            out.append({
                "name": tool["name"][:100],
                "description": str(tool.get("description", ""))[:500],
                "arguments": [str(k)[:60] for k in props][:30],
            })
        return out

    return _with_server(name, job, spawn=spawn, cancelled=cancelled)


def call_tool(
    name: str, tool: str, arguments: dict, *, spawn=subprocess.Popen, cancelled=lambda: False
) -> str:
    """Run one tool the person chose, with the arguments they saw; returns
    its text answer (capped). Pictures and other content are named, not kept."""

    from ghostcursor import audit

    if not isinstance(arguments, dict):
        raise ValueError("the arguments must be a JSON object")

    def job(server):
        result = server.request("tools/call", {"name": str(tool), "arguments": arguments})
        parts = []
        for item in result.get("content", []) if isinstance(result.get("content"), list) else []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
            elif isinstance(item, dict):
                parts.append(f"[{str(item.get('type', 'other'))[:20]} not shown]")
        text = "\n".join(parts)
        if len(text) > MAX_RESULT:
            text = text[:MAX_RESULT] + "\n[cut: the answer was longer]"
        if result.get("isError") is True:
            raise RuntimeError(f"the tool said: {text[:300] or 'error'}")
        return text

    try:
        text = _with_server(name, job, spawn=spawn, cancelled=cancelled)
    except PermissionError:
        raise  # refused before anything left: nothing to record
    except BaseException:
        audit.record("mcp_call", outcome="failed")
        raise
    audit.record("mcp_call", outcome="answered")
    return text
