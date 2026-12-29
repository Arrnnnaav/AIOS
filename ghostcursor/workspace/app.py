"""The workspace app (D178):  py -3.12 -m ghostcursor.workspace.app [--window|--dock] <topic>  |  --ask-file <path>

The console workspace (D173) as a small desktop island with an optional full
window: a local page served on 127.0.0.1 and shown by Edge in app mode. The page is a
view; everything it does goes through the same ``Workspace`` the console uses.

Trust boundary: any local process or web page can reach 127.0.0.1, so every
request must carry the per-launch token and the exact Host (no DNS
rebinding), and every API call is a JSON POST (a cross-site form cannot send
one without a preflight this server never answers). Window handles stay in
this process; the page sees window numbers only. Act uses the same approved
plan and observed-control harness as the console path.
"""

from __future__ import annotations

import ghostcursor.overlay.dpi  # noqa: F401  (rule 4: before any overlay)

import hmac
import json
import math
import os
import re
from dataclasses import replace
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from ghostcursor import policy, redact, settings
from ghostcursor.brief import brief_path
from ghostcursor.workspace import connectors
from ghostcursor.workspace.agents import notes as agent_notes
from ghostcursor.workspace.contracts import POINT_PREFIX
from ghostcursor.workspace.github import GitHubConnector

PAGE = Path(__file__).with_name("app.html")
MAX_FILE_CHARS = 100_000
MAX_FILE_BYTES = 400 * 1024


def read_text_file(path: str) -> tuple[str, str]:
    """(file name, text) of a text, PDF or Word file the user right-clicked,
    with Ask a file's limits; ValueError for anything else. Read locally;
    nothing is sent until the user asks a question about it."""

    file = Path(path)
    try:
        if file.suffix.lower() in (".pdf", ".docx", ".png", ".jpg", ".jpeg"):
            from ghostcursor.workspace import documents

            if not file.is_file() or file.stat().st_size > documents.MAX_BYTES:
                raise ValueError("choose a file under 8 MB")
            return file.name[:120], documents.text_of(file.name, file.read_bytes())
        if not file.is_file() or file.stat().st_size > MAX_FILE_BYTES:
            raise ValueError("choose a text file under 400 KB")
        text = file.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("that file is not UTF-8 text") from None
    except OSError:
        raise ValueError("that file could not be read") from None
    if not text.strip() or len(text) > MAX_FILE_CHARS or "\0" in text:
        raise ValueError("choose a text file under 100,000 characters")
    return file.name[:120], text


MAX_BODY = 512 * 1024  # a 100,000-character file in JSON
MAX_FILE_BODY = 12 * 1024 * 1024  # an 8 MB PDF or Word file, as base64 (file_text only)
QUIT_AFTER_S = (
    90.0  # no poll this long: the window is closed (a hidden tab polls ~1/min)
)
APP_TITLE = "Orbyn"  # the page's <title>; its window is never offered for binding
EDGE = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / (
    r"Microsoft\Edge\Application\msedge.exe"
)
ACTIVITY_LABELS = frozenset(
    {
        "Signing in",
        "Thinking",
        "Researching",
        "Deep research",
        "Running a crew",
        "Asking file",
        "Suggesting ways",
        "Planning",
        "Designing the agent",
        "Saving the agent",
        "Starting the agent",
        "Handing off",
        "Opening",
        "Editing plan",
        "Pointing",
        "Saving point",
        "Acting",
        "Doing it",
        "Getting the voice",
        "Guiding",
        "Listening",
        "Watching",
        "Hearing the video",
        "Brain",
        "Extracting facts",
        "Checking a document",
        "Rewriting",
        "Comparing facts",
        "Testing a model",
        "Comparing documents",
        "Deciding",
        "Counting",
        "Working on a web page",
        "Work",
    }
)
CONNECTOR_ACTIONS = frozenset(
    {
        "calendar_connect",
        "calendar_disconnect",
        "calendar_agenda",
        "mail_connect",
        "mail_disconnect",
        "mail_unread",
        "mail_to_brain",
    }
)
#: Background job kinds -> activity label. All read-only (no Act).
def _web_task_args(body: dict) -> tuple[str, str]:
    """(url, goal) of a background web task request (D202), checked."""

    url, goal = body.get("url"), body.get("goal")
    if not isinstance(url, str) or not isinstance(goal, str):
        raise ValueError("give a web address and what to do there")
    url, goal = url.strip(), " ".join(goal.split())
    if url and not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    if not url or len(url) > 2000 or not goal or len(goal) > 500 or "\0" in goal + url:
        raise ValueError("give a web address and what to do there (under 500 characters)")
    return url, goal


JOB_KINDS = {
    "research": "Researching",
    "deep": "Deep research",
    "crew": "Running a crew",
}
ACTIVITY_STATES = frozenset({"running", "finished", "stopped", "failed", "interrupted"})
ROUTINE_SECONDS = {"hourly": 3600, "daily": 86400, "weekdays": 86400, "weekly": 604800}


def suggested_routines(
    jobs: list[dict], routines: list[dict], dismissed=()
) -> list[str]:
    """Research questions asked at least twice in the job inbox that are not
    routines yet: HeyClicky's proactive suggestions, from Orbyn's own local
    history instead of watching the screen. Only offered; nothing runs until
    the user makes it a routine."""

    def key(text: str) -> str:
        return " ".join(str(text).casefold().split())

    taken = {key(r["question"]) for r in routines} | {key(d) for d in dismissed}
    counts, first = {}, {}
    for job in jobs:
        if job.get("kind", "research") != "research" or job.get("routine"):
            continue
        k = key(job["question"])
        counts[k] = counts.get(k, 0) + 1
        first.setdefault(k, job["question"])
    return [first[k] for k, n in counts.items() if n >= 2 and k not in taken][:3]


def next_due(cadence: str, now: float) -> float:
    """When a routine runs next: one period on, and for ``weekdays`` the next
    Monday-to-Friday day in local time (HeyClicky and Aside schedule the same)."""

    due = now + ROUTINE_SECONDS[cadence]
    while cadence == "weekdays" and time.localtime(due).tm_wday >= 5:
        due += 86400
    return due


def _claims(answer: str) -> list[str]:
    # A rendered answer lists claims as "- text (status) [s1][s2]"; source ids
    # are renumbered every run, so compare the claim text without them.
    return [
        re.sub(r"(\s*\[s\d+\])+$", "", line[2:]).strip()
        for line in answer.splitlines()
        if line.startswith("- ")
    ]


def _same_claim(a: str, b: str) -> bool:
    # A reworded claim is the same claim; a changed number never is.
    from rapidfuzz import fuzz

    numbers = lambda s: set(re.findall(r"\d+(?:[.,]\d+)*", s))
    return (
        numbers(a) == numbers(b)
        and fuzz.token_set_ratio(a.casefold(), b.casefold()) >= 90
    )


def new_claims(answer: str, previous: str) -> list[str]:
    """Claims in a routine's answer that its previous run did not make (as in
    HeyClicky routines: later runs report what changed). Matched on this
    computer only; nothing extra is sent to a model."""

    seen = _claims(previous)
    return [c for c in _claims(answer) if not any(_same_claim(c, s) for s in seen)]


def _tail_lines(path: Path, count: int, chunk: int = 256 * 1024) -> list[str]:
    """The last ``count`` lines of a log, reading only its end, so the receipt
    stays quick however long the log grows. Raises OSError like read_text."""

    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        start = max(0, size - chunk)
        handle.seek(start)
        data = handle.read()
    lines = data.decode("utf-8", "replace").splitlines()
    if start > 0:
        lines = lines[1:]  # the first line is probably cut in half
    return lines[-count:]


def _agent_goals() -> list[dict]:
    """Suggestions waiting for the person (never acted on here)."""

    try:
        from ghostcursor.workspace import agent_inbox

        return [
            {"id": r["id"], "goal": str(r.get("goal", ""))[:300], "why": str(r.get("why", ""))[:200]}
            for r in agent_inbox.waiting()
        ]
    except Exception:
        return []


_last_error_log = [0.0]


def _note_request_error(now=None, gap_s: float = 60.0) -> bool:
    """At most one request-error log a minute, so a request that fails on
    every poll cannot fill the disk."""

    now = time.monotonic() if now is None else now
    if now - _last_error_log[0] < gap_s:
        return False
    _last_error_log[0] = now
    return True


def _fresh(folder: Path, stem: str, suffix: str) -> Path:
    """A new file name in ``folder`` that never overwrites an earlier export:
    stem-YYYYMMDD-HHMMSS.suffix, with -2, -3... if that exists too."""

    folder.mkdir(parents=True, exist_ok=True)
    # A name, never a path: no separators, no "..", whatever the stem holds.
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-") or "export"
    base = f"{safe}-{time.strftime('%Y%m%d-%H%M%S')}"
    n = 1
    while True:
        out = folder / (f"{base}{suffix}" if n == 1 else f"{base}-{n}{suffix}")
        try:  # created here, exclusively: two exports in one second never share it
            out.open("x").close()
            return out
        except FileExistsError:
            n += 1


def _local_model_up() -> bool:
    """Is the local model server (Ollama) accepting connections? A loopback
    connect only; nothing leaves this computer."""

    try:
        with socket.create_connection(("127.0.0.1", 11434), timeout=0.2):
            return True
    except OSError:
        return False


class App:
    """One worker thread owns the Workspace and its Brain (sqlite is
    single-thread); request threads only queue jobs and set events."""

    def __init__(self, topic: str, *, make_workspace=None, clock=time.time):
        self.clock = clock
        self.jobs = ThreadPoolExecutor(1, thread_name_prefix="orbyn-workspace")
        self.signal = threading.Event()  # Enter / "Done" from the page
        self.stop = threading.Event()  # the page's Stop button
        self.status: deque[str] = deque(maxlen=40)
        self._codes: dict[str, float] = {}  # one-time launch codes -> expiry
        self._rating: str | None = None  # Right/Wrong on the pointer shown
        self._speaker = None  # read-aloud voice, made on first use
        self.skill_repair = None  # an offered skill update, awaiting the person's OK
        self._codes_lock = threading.Lock()
        self.busy = ""
        self._claim = threading.Lock()
        self.windows: list = []  # the last bindable list; the page sees indexes
        self.pending_point = None
        self.memories: list[dict] = []
        self.seen = time.monotonic()  # the page's last poll
        self.claude = None  # the Claude Code run on the card (D218)
        self.listener = None  # the wake-word Listener, when it runs
        self.voice_to = None  # the island's voice(text), when it is shown
        #: A file handed over by "Ask Orbyn about this file" (name, text),
        #: waiting for the page to open it. In memory only; taken once.
        self.offered_file: tuple[str, str] | None = None
        self.paused = False
        self.downloads = Path.home() / "Downloads"  # where a handoff is saved
        self.skills_dir = None  # saved workflows; None is the usual folder
        self.ws = self.jobs.submit(
            make_workspace or (lambda: _default_workspace(topic))
        ).result()
        self.activity_path = brief_path(self.ws.root, self.ws.topic).with_suffix(
            ".activity.json"
        )
        self.activity = self._load_activity()
        if any(row["state"] == "running" for row in self.activity):
            for row in self.activity:
                if row["state"] == "running":
                    row["state"] = "interrupted"
            self._save_activity()
        self._job_lock = threading.RLock()
        self.background_id: str | None = None
        #: How the last background web task (D202) ended, in plain words.
        self.web_result = ""
        #: One-time approval codes (D202): code -> (url, goal, expiry).
        self._web_codes: dict[str, tuple[str, str, float]] = {}
        self.quit_requested = threading.Event()
        self.github = GitHubConnector()
        self.job_path = brief_path(self.ws.root, self.ws.topic).with_suffix(
            ".jobs.json"
        )
        self.background_jobs = self._load_background_jobs()
        if any(row["state"] == "running" for row in self.background_jobs):
            for row in self.background_jobs:
                if row["state"] == "running":
                    row["state"], row["ended"] = "interrupted", self.clock()
            self._save_background_jobs()
        self.routine_path = brief_path(self.ws.root, self.ws.topic).with_suffix(
            ".routines.json"
        )
        self.routines = self._load_routines()
        self._undo_plan = None
        #: (plan, next step) after a Do it for me run that did not reach its end.
        self._resume: tuple | None = None
        #: Files being read now: id -> ([page, pages], stop).
        self.readings: dict[str, tuple[list[int], threading.Event]] = {}
        self._recover_run()
        self.companion_idle = settings.companion_idle()  # the island reads it live
        self.dismissed_suggestions: set[str] = set()  # this session only
        #: Ideas for you (proactive offers, local signals only), refreshed on
        #: their own thread at most every IDEAS_S; dismissals are kept on disk.
        self.ideas: list[dict] = []
        self._ideas_at = 0.0
        self._ideas_running = False
        self._ideas_lock = threading.Lock()
        self.offer_about = ""  # the message the chat's offer was made on
        self.jobs.submit(self._refresh).result()

    # --- worker-side ------------------------------------------------------------

    def _load_activity(self) -> list[dict[str, str]]:
        try:
            if self.activity_path.stat().st_size > 64 * 1024:
                raise ValueError("activity history too large")
            rows = json.loads(self.activity_path.read_text(encoding="utf-8"))
            if not isinstance(rows, list) or any(
                not isinstance(row, dict)
                or not isinstance(row.get("label"), str)
                or not isinstance(row.get("state"), str)
                or row.get("label") not in ACTIVITY_LABELS
                or row.get("state") not in ACTIVITY_STATES
                or set(row) != {"label", "state"}
                for row in rows
            ):
                raise ValueError("invalid activity history")
            return rows[-20:]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, UnicodeError, RecursionError):
            self.activity_path = None  # keep an unreadable file intact
            self.say(
                "Activity history could not be read; this session stays in memory."
            )
            return []

    def _save_activity(self) -> None:
        if self.activity_path is None:
            return
        partial = None
        try:
            self.activity_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.activity_path.parent,
                prefix=self.activity_path.name + ".",
                suffix=".tmp",
                delete=False,
            ) as output:
                partial = Path(output.name)
                json.dump(self.activity, output)
            os.replace(partial, self.activity_path)
        except OSError:
            self.activity_path = None
            self.say(
                "Activity history could not be saved; this session stays in memory."
            )
        finally:
            if partial is not None:
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass

    def _load_background_jobs(self) -> list[dict]:
        try:
            if self.job_path.stat().st_size > 8 * 1024 * 1024:  # 20 full answers, escaped
                raise ValueError("job inbox too large")
            rows = json.loads(self.job_path.read_text(encoding="utf-8"))
            keys = {"id", "question", "answer", "state", "created", "ended", "routine"}
            if not isinstance(rows, list) or any(
                not isinstance(row, dict)
                or set(row) - {"pinned", "archived", "kind"} != keys
                or row.get("kind", "research") not in JOB_KINDS
                or not isinstance(row.get("pinned", False), bool)
                or not isinstance(row.get("archived", False), bool)
                or not isinstance(row["id"], str)
                or len(row["id"]) != 16
                or any(c not in "0123456789abcdef" for c in row["id"])
                or not isinstance(row["question"], str)
                or len(row["question"]) > 500
                or not isinstance(row["answer"], str)
                or len(row["answer"]) > 24_000
                or not isinstance(row["state"], str)
                or row["state"] not in ACTIVITY_STATES
                or not isinstance(row["created"], (int, float))
                or row["ended"] is not None
                and not isinstance(row["ended"], (int, float))
                or not isinstance(row["routine"], str)
                or len(row["routine"]) > 16
                for row in rows
            ):
                raise ValueError("invalid job inbox")
            for row in rows:
                row.setdefault("pinned", False)
                row.setdefault("archived", False)
                row.setdefault("kind", "research")
            return rows[-20:]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, UnicodeError, RecursionError):
            self.job_path = None
            self.say("Job inbox could not be read; this session stays in memory.")
            return []

    def _save_background_jobs(self) -> None:
        if self.job_path is None:
            return
        partial = None
        try:
            self.job_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.job_path.parent,
                prefix=self.job_path.name + ".",
                suffix=".tmp",
                delete=False,
            ) as output:
                partial = Path(output.name)
                json.dump(self.background_jobs, output)
            os.replace(partial, self.job_path)
        except OSError:
            self.job_path = None
            self.say("Job inbox could not be saved; this session stays in memory.")
        finally:
            if partial is not None:
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass

    def _load_routines(self) -> list[dict]:
        try:
            if self.routine_path.stat().st_size > 64 * 1024:
                raise ValueError("routine file too large")
            rows = json.loads(self.routine_path.read_text(encoding="utf-8"))
            if (
                not isinstance(rows, list)
                or len(rows) > 20
                or any(
                    not isinstance(row, dict)
                    or set(row) - {"failures"}
                    != {"id", "question", "cadence", "next_due", "enabled"}
                    or type(row.get("failures", 1)) is not int
                    or not 1 <= row.get("failures", 1) <= 64
                    or not isinstance(row["id"], str)
                    or len(row["id"]) != 16
                    or any(c not in "0123456789abcdef" for c in row["id"])
                    or not isinstance(row["question"], str)
                    or not 1 <= len(row["question"]) <= 500
                    or row["cadence"] not in ROUTINE_SECONDS
                    or not isinstance(row["next_due"], (int, float))
                    or not math.isfinite(row["next_due"])
                    or not isinstance(row["enabled"], bool)
                    for row in rows
                )
            ):
                raise ValueError("invalid routine file")
            return rows
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
            self.routine_path = None
            self.say("Routines could not be read; this session stays in memory.")
            return []

    def _save_routines(self) -> bool:
        if self.routine_path is None:
            return False
        partial = None
        try:
            self.routine_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.routine_path.parent,
                prefix=self.routine_path.name + ".",
                suffix=".tmp",
                delete=False,
            ) as output:
                partial = Path(output.name)
                json.dump(self.routines, output)
            os.replace(partial, self.routine_path)
            return True
        except OSError:
            self.routine_path = None
            self.say("Routines could not be saved; this session stays in memory.")
            return False
        finally:
            if partial is not None:
                try:
                    partial.unlink(missing_ok=True)
                except OSError:
                    pass

    def has_enabled_routines(self) -> bool:
        with self._job_lock:
            return any(row["enabled"] for row in self.routines)

    def tick_routines(self) -> None:
        if self.busy or self.quit_requested.is_set():
            return
        now = self.clock()
        with self._job_lock:
            due = next(
                (
                    row
                    for row in self.routines
                    if row["enabled"] and row["next_due"] <= now
                ),
                None,
            )
            if due is None:
                return
            missed = due["next_due"]
            due["next_due"] = next_due(due["cadence"], now)
            if not self._save_routines():
                due["enabled"] = False
                self.say(
                    "A routine was paused because its next time could not be saved."
                )
                return
            try:
                self.start_research_job(due["question"], routine=due["id"])
            except ValueError:  # another request claimed the worker: still due,
                due["next_due"] = missed  # so the next free tick runs it, not
                self._save_routines()  # the next period
                return

    def _routine_retry(self, rid: str, failed: bool) -> None:
        """A failed routine run (a network blip) retries in 5, 10, 20... minutes,
        capped at an hour and never later than its next period, instead of
        waiting a whole period. Caller holds _job_lock."""

        row = next((r for r in self.routines if r["id"] == rid), None)
        if row is None:
            return
        if not failed:
            if row.pop("failures", None) is not None:
                self._save_routines()
            return
        # the count is saved with the routine, so a restart keeps the backoff
        row["failures"] = min(row.get("failures", 0) + 1, 64)
        if not row["enabled"]:
            self._save_routines()
            return
        wait = min(300 * 2 ** (row["failures"] - 1), 3600)
        row["next_due"] = min(row["next_due"], self.clock() + wait)
        self._save_routines()

    def _refresh(self) -> None:
        brain = self.ws.brain
        self.memories = [
            {
                k: v
                for k, v in asdict(m).items()
                if k in ("mid", "kind", "text", "scope", "origin")
            }
            for m in brain.list()
        ]
        self.plan_memories = [  # read here: sqlite belongs to this thread
            m.text for m in map(brain.get, self.ws.plan_memories) if m is not None
        ]
        self.paused = brain.paused

    def _begin_run(self, label: str, fn):
        # Claimed on the request thread, so a second request is refused, not
        # queued, and a Stop pressed before the job starts is kept.
        if not self._claim.acquire(blocking=False):
            raise ValueError(f"busy: {self.busy}")
        self.stop.clear()
        if self.quit_requested.is_set():
            self._claim.release()
            raise ValueError("Orbyn is quitting")
        self.busy = label
        self.signal.clear()
        safe_label = (
            label if isinstance(label, str) and label in ACTIVITY_LABELS else "Work"
        )
        row = {"label": safe_label, "state": "running"}
        self.activity.append(row)
        self.activity = self.activity[-20:]
        self._save_activity()

        def job():
            try:
                return fn()
            finally:
                self._refresh()

        try:
            return self.jobs.submit(job), row
        except BaseException:
            row["state"] = "failed"
            self._save_activity()
            self.busy = ""
            self._claim.release()
            raise

    def _finish_run(self, future, row):
        try:
            result = future.result()
            row["state"] = "stopped" if self.stop.is_set() else "finished"
            return result
        except BaseException:
            row["state"] = "stopped" if self.stop.is_set() else "failed"
            raise
        finally:
            self._save_activity()
            self.busy = ""
            self.background_id = None
            self._claim.release()

    def run(self, label: str, fn):
        """Run ``fn`` on the worker; one long job at a time (the page waits)."""

        future, row = self._begin_run(label, fn)
        try:
            result = self._finish_run(future, row)
        except CancelledError:
            raise ValueError("Stopped.") from None
        if row["state"] == "stopped" and not result and label in ("Planning", "Suggesting ways"):
            raise ValueError("Stopped.")  # not "the model is not available"
        return result

    def start_research_job(
        self, question: str, *, routine: str = "", kind: str = "research"
    ) -> str:
        """A background job (HeyClicky "Jobs", read-only here): cited research,
        deep research (files cited claims to the Brain as candidates), or a
        crew (whose plan steps only propose, rule 2). Stop lands between
        steps."""

        question = " ".join(question.split())
        if not question or len(question) > 500 or "\0" in question:
            raise ValueError("ask a research question under 500 characters")
        if kind not in JOB_KINDS:
            raise ValueError("unknown job kind")
        question = redact.scrub(question)[0][:500]
        jid = secrets.token_hex(8)
        entry = {
            "id": jid,
            "question": question,
            "answer": "",
            "state": "running",
            "created": self.clock(),
            "ended": None,
            "routine": routine,
            "pinned": False,
            "archived": False,
            "kind": kind,
        }
        stop = self.stop.is_set
        work = {
            "research": lambda: self.ws.research(
                question, cancelled=stop, record=False
            ),
            # Background jobs are read-only (CLAUDE.md): nothing filed to the
            # Brain, no skill, plan, brief or deck written behind the person.
            "deep": lambda: self.ws.deep_dive(
                question, cancelled=stop, file_to_brain=False
            ).as_text(),
            "crew": lambda: self.ws.crew(
                question, cancelled=stop, read_only=True
            ).as_text(),
        }[kind]
        future, row = self._begin_run(JOB_KINDS[kind], work)
        self.background_id = jid
        with self._job_lock:
            self.background_jobs.append(entry)
            if len(self.background_jobs) > 20:
                oldest = next(
                    (
                        i
                        for i, job in enumerate(self.background_jobs)
                        if not job["pinned"] and job is not entry  # not the new one
                    ),
                    0,
                )
                self.background_jobs.pop(oldest)
            self._save_background_jobs()

        def done(_):
            try:
                answer = self._finish_run(future, row)
            except BaseException:
                answer = ""
            with self._job_lock:
                entry["state"] = row["state"]
                entry["answer"] = (
                    redact.scrub(str(answer))[0][:24_000]
                    if row["state"] in ("finished", "stopped")  # Stop keeps what came back
                    else ""
                )
                entry["ended"] = self.clock()
                self._save_background_jobs()
                if routine:
                    self._routine_retry(routine, row["state"] == "failed")

        future.add_done_callback(done)
        return jid

    #: How often Ideas for you looks at the to-dos and calendar again.
    IDEAS_S = 15 * 60

    def _ideas_path(self) -> Path:
        return Path(self.ws.root) / "ideas-dismissed.json"

    def _dismissed_ideas(self) -> set[str]:
        try:
            keys = json.loads(self._ideas_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        return {k for k in keys if isinstance(k, str)} if isinstance(keys, list) else set()

    def _ideas_now(self) -> list[dict]:
        """The cached ideas; starts a refresh on its own thread when stale,
        so the page's state read never waits on the calendar."""

        with self._ideas_lock:
            stale = time.monotonic() - self._ideas_at > self.IDEAS_S or not self._ideas_at
            if stale and not self._ideas_running:
                self._ideas_running = True
                threading.Thread(target=self._refresh_ideas, daemon=True, name="orbyn-ideas").start()
            return [dict(i) for i in self.ideas]

    def _refresh_ideas(self) -> None:
        from ghostcursor.workspace import ideas, todos

        events: list = []
        try:
            if connectors.calendar_connected():
                events = connectors.agenda(days=2)
        except Exception:
            events = []  # offline or broken calendar: to-dos only
        try:
            items = todos.items(self.ws.root)
        except Exception:
            items = []
        import datetime as _dt

        fresh = None
        try:
            fresh = ideas.build(
                todos=items,
                events=events,
                now=_dt.datetime.now().isoformat(timespec="minutes"),
                dismissed=self._dismissed_ideas(),
            )
        finally:  # a failure must not stop Ideas refreshing for the session (review)
            with self._ideas_lock:
                if fresh is not None:
                    self.ideas = fresh
                self._ideas_at, self._ideas_running = time.monotonic(), False

    #: How long an approval shown for a web task stays good (D202).
    WEB_APPROVAL_S = 120

    def start_web_task(self, goal: str, url: str) -> None:
        """D202: one approved task in Orbyn's own hidden browser, as an
        Activity job; Stop (the island's too) ends it. Called only from the
        web_task action, after the person's approval."""

        from ghostcursor.harness import background
        from ghostcursor.workspace.__main__ import DEFAULT_ACT_DENY

        stop = self.stop.is_set
        deny = tuple(dict.fromkeys([*self.ws.active_deny])) or tuple(DEFAULT_ACT_DENY)
        self.web_result = ""

        def work():
            try:
                result = background.web_task(
                    goal, url, gateway=self.ws.gateway, approved=True, stop=stop, deny=deny
                )
            except Exception as exc:
                self.web_result = f"not done: {exc}"[:300]
                raise
            self.web_result = background.summary(result)[:300]
            return result

        future, row = self._begin_run("Working on a web page", work)
        future.add_done_callback(lambda _: self._finish_quietly(future, row))

    def _finish_quietly(self, future, row) -> None:
        try:
            self._finish_run(future, row)
        except BaseException:
            pass  # the outcome is in web_result and the Activity row

    #: A launch code opens the page once, within this many seconds.
    LAUNCH_CODE_S = 60

    def launch_code(self) -> str:
        """A one-time code for opening the page in a browser that keeps its
        history (no Edge): the URL it leaves behind no longer opens anything,
        unlike the page token."""

        code = secrets.token_urlsafe(24)
        now = self.clock()
        with self._codes_lock:
            for old in [c for c, until in self._codes.items() if until < now]:
                del self._codes[old]  # expired, never used
            self._codes[code] = now + self.LAUNCH_CODE_S
        return code

    def use_launch_code(self, code: str) -> bool:
        with self._codes_lock:
            until = self._codes.pop(code, None)
        return until is not None and self.clock() <= until

    def say(self, line: str) -> None:
        line = str(line)
        # What the person is asked to approve is shown whole (rule 2): the
        # session's line starts with its phase, "[approve] ...".
        whole = line.startswith(("[approve]", "[confirm_risk]", "Approve to let Orbyn do"))
        self.status.append(line if whole else line[:300])

    def heard(self, text: str) -> None:
        """A spoken request ("Hey Bro ..." or the hotkey, D182): a message to
        Orbyn, like typing it. Only direct commands act (D215, D217)."""

        from ghostcursor.listen import STOP_WORDS

        if re.sub(r"[^a-z ]", "", text.casefold()).strip() in STOP_WORDS:
            self.handle("stop", {})  # by voice too; ESC and the button as always
            self.say("Stopped.")
            return
        if self.voice_to is not None:  # the island shows it and the reply on its card
            self.say(f"Heard: {text}")
            self.voice_to(text)
            return
        if self.busy:
            # Never in place of a question still waiting for an answer.
            if not (self.status and self.status[-1].startswith(("[approve]", "[confirm_risk]"))):
                self.say(f"Heard you, but Orbyn is busy: {self.busy}")
            return
        self.say(f"Heard: {text}")

        def send():
            try:
                self.handle("say", {"text": text, "spoken": True})
            except Exception as exc:
                self.say(f"Could not send: {exc}")

        threading.Thread(target=send, daemon=True).start()

    def signalled(self) -> bool:
        if self.signal.is_set():
            self.signal.clear()
            return True
        return False

    def hwnds(self, numbers) -> list[int]:
        chosen = [
            self.windows[n].hwnd
            for n in numbers
            if isinstance(n, int) and 0 <= n < len(self.windows)
        ]
        if not chosen:
            raise ValueError("choose at least one window")
        return chosen

    # --- the page's view --------------------------------------------------------

    def state(self) -> dict:
        ws = self.ws
        proposal = ws.proposal
        with self._job_lock:
            background_jobs = [dict(row) for row in reversed(self.background_jobs)]
            background_jobs.sort(key=lambda row: not row["pinned"])
            routines = [dict(row) for row in self.routines]
        done = sorted(
            (
                j
                for j in background_jobs
                if j["routine"] and j["state"] == "finished" and j["answer"]
            ),
            key=lambda j: j["ended"] or 0,
        )
        last: dict[str, str] = {}
        for job in done:
            if job["routine"] in last:
                job["new_claims"] = new_claims(job["answer"], last[job["routine"]])[:20]
            last[job["routine"]] = job["answer"]
        return {
            "offered_file": self.offered_file[0] if self.offered_file else "",
            # Only while that very plan is the current one: an edit moves steps.
            "resume": self._resume[1] if self._resume and ws.plan is self._resume[0] else 0,
            "topic": ws.topic,
            "project": ws.current_project(),
            "goal": ws.goal,
            "turns": [{"speaker": t.speaker, "text": t.text} for t in ws.turns[-200:]],
            "answered_by": getattr(ws.gateway, "last_answer_provider", None),
            "plan": None
            if proposal is None
            else {
                "revision": proposal.revision,
                "steps": [s.describe() for s in proposal.plan.steps],
            },
            "memories": self.memories,
            "company_brain_available": ws.knowledge is not None,
            "suggest": ws.suggestion,
            "ideas": [
                {
                    "title": i.title,
                    "summary": i.summary,
                    "assumptions": list(i.assumptions),
                    "unknowns": list(i.unknowns),
                }
                for i in ws.ideas
            ],
            "plan_memories": self.plan_memories,
            "agents": [
                {
                    "name": a.name,
                    "description": a.description,
                    "notes": agent_notes(ws.root, a.name)[-5:],
                }
                for a in ws.agents()
            ],
            "draft_agent": ws.draft_agent.as_text() if ws.draft_agent else "",
            "paused": self.paused,
            "busy": self.busy,
            "activity": list(reversed(self.activity)),
            "jobs": background_jobs,
            "routines": routines,
            "for_you": self._ideas_now(),  # Ideas for you ("ideas" is Ideate's)
            "suggested_routines": suggested_routines(
                background_jobs, routines, self.dismissed_suggestions
            ),
            "github_connected": self.github.connected(),
            "calendar_connected": connectors.calendar_connected(),
            "mail_connected": connectors.mail_connected(),
            "background_id": self.background_id,
            "web_result": self.web_result,
            "status": list(self.status),
            "research": len(ws.research_graphs),
            "point_prefix": POINT_PREFIX,
            "vision": settings.jev_vision(),
            # D187: offered only when IT named a gateway; the person opts in.
            "company_offered": policy.company_endpoint() is not None,
            "company_on": settings.company_gateway(),
            "crash_offered": policy.crash_endpoint() is not None,
            "crash_on": settings.crash_reports(),
            "companion_idle": self.companion_idle,
            "natural_voice": self.natural_voice(),
            "autostart": autostart_on(),
            "read_aloud": settings.read_aloud(),
            "wake_word": settings.listening()[0],
            "claude_code": _claude_ready(),
            "claude": self.claude.view() if self.claude else None,
            "teamwork": settings.teamwork(),
            "act_without_mouse": settings.act_without_mouse(),
            "guides": [
                {"name": g[0], "about": g[1][:200]} for g in _guides_all()
            ],
            "skills": _skill_names(self.skills_dir),
            "team_owner": _team_role() == "owner",
            "runs": self.runs()[:10],
            "skill_repair": None
            if self.skill_repair is None
            else {"skill": self.skill_repair["skill"], "changes": self.skill_repair["changes"]},
            "autostart_possible": _packaged_exe() is not None,
            # Scrub private details before a cloud model: the person's
            # switch, or forced on by the organisation (never forced off).
            "redact": policy.redact_egress() or settings.redact_egress(),
            "redact_forced": policy.redact_egress(),
            "keep_secrets_hidden": settings.keep_secrets_hidden(),
            # Names no pattern can know; shown only on this computer's page.
            "private_terms": list(settings.own_private_terms()),
            # The person's own air gap: only a model on this computer answers.
            "local_only": settings.local_only(),
            # With the air gap on, is a model on this computer answering?
            # None: not asked (the switch is off).
            "local_ready": _local_model_up() if settings.local_only() else None,
            # Read-only access for another agent on this computer.
            "agent_access": settings.agent_access(),
            # Goals another agent suggested, waiting for the person.
            "agent_goals": _agent_goals(),
            "agent_command": f'"{sys.executable}" '
            + ("--agent-server" if getattr(sys, "frozen", False) else "-m ghostcursor.agent_server"),
            "private_terms_org": len(policy.private_terms()),
            "egress": policy.max_egress(),  # D180: set by the organisation
            "managed": policy.managed(),
            "org_egress": policy.org_max_egress(),
        }

    # --- actions ----------------------------------------------------------------

    def handle(self, action: str, body: dict):
        ws = self.ws
        text = body.get("text")
        text = text.strip() if isinstance(text, str) else ""
        if action == "teamwork":  # D194: one person's tool until they turn this on
            settings.set_teamwork(body.get("on") is True)
            return {}
        if action == "act_without_mouse":  # D196: off until the person turns it on
            settings.set_act_without_mouse(body.get("on") is True)
            return {}
        if action == "wake_word":
            on = body.get("on") is True
            settings._set("wake_word", on, None)
            if self.listener is not None:
                self.listener.wake, self.listener.armed_until = on, 0.0
            return {"restart": on and self.listener is None}
        if action == "read_aloud":  # say chat replies with Windows' voice
            settings.set_read_aloud(body.get("on") is True)
            if not settings.read_aloud() and self._speaker is not None:
                self._speaker.stop()
            return {}
        if action == "voice_install":  # one download, only when pressed (D216)
            from ghostcursor import natural

            self.run("Getting the voice", natural.install)
            if self._speaker is not None:  # the next reply uses it
                self._speaker.close()
                self._speaker = None
            settings.set_read_aloud(True)
            self.speak("This is my new voice.")
            return {}
        if action == "today":  # asked for, never polled: it may reach the calendar and mail
            return self.today()
        if action == "watch":  # Watch me, then repeat: record the clicks as a plan
            hwnds = self.hwnds(body.get("windows", []))
            seconds = min(max(int(_whole(body.get("seconds", 600))), 30), 1800)
            steps = self.run("Watching", lambda: self._watch(hwnds, seconds))
            return {"steps": steps}
        if action == "skill_save":  # keep the current plan as a reusable skill
            from ghostcursor.workspace import task_skills

            if ws.plan is None:
                raise ValueError("no plan to save yet")
            path = task_skills.save_skill(str(body.get("name", "")), ws.plan, dest_dir=self.skills_dir)
            return {"name": path.stem}
        if action == "skill_use":  # a saved skill becomes the plan (approve as usual)
            from ghostcursor.workspace import task_skills

            plan = task_skills.load_skill(str(body.get("name", "")), dest_dir=self.skills_dir)
            if plan is None:
                raise ValueError("no such skill")
            ws._propose(plan)
            ws.active_skill = task_skills._slug(str(body.get("name", "")))
            return {"steps": len(plan.steps)}
        if action == "skill_repair":  # the person's OK (or no) to update a skill
            from ghostcursor.workspace import task_skills

            repair, self.skill_repair = self.skill_repair, None
            if repair is None:
                raise ValueError("nothing to update")
            if body.get("apply") is True:
                task_skills.save_skill(repair["skill"], repair["plan"], dest_dir=self.skills_dir)
                return {"updated": len(repair["changes"])}
            return {"updated": 0}
        if action == "undo_plan":  # reverse the last Do-it-for-me run, as a plan to approve
            last = next(
                (
                    r for r in self.runs()
                    if r.get("mode") == "act"
                    and (r.get("done") or r.get("tried") or str(r.get("ended", "")).startswith("interrupted"))
                ),
                None,
            )
            if last is None:
                raise ValueError("no Do it for me run to undo")
            apps = ", ".join(last.get("apps") or []) or "the app"
            need = (
                f"Undo the changes Orbyn just made in {apps} (it did {last['done']} "
                "step(s); some may have changed nothing"
                + ("; it may have done one more" if last.get("tried") or str(last.get("ended", "")).startswith("interrupted") else "")
                + "), using the app's own Undo "
                "(its button, or the Edit menu's Undo), and nothing else"
            )
            plan = self.run("Planning", lambda: ws._plan_for(need, cancelled=self.stop.is_set))
            if plan is None:
                raise ValueError("No plan: the model is not available.")
            ws._propose(plan)
            self._undo_plan = plan  # its goal is the undo, not the person's goal
            return {"steps": len(plan.steps)}
        if action == "playbook_report":  # the owner's view: where people get stuck
            from ghostcursor.workspace import team

            if team.role() != "owner":
                raise ValueError("only the team owner sees the playbook report")
            rows = team.playbook_report()
            return {"rows": [{k: r[k] for k in ("skill", "step", "right", "wrong", "pcs")} for r in rows[:50]]}
        if action in ("guide_import", "guide_delete"):  # SKILL.md know-how; starts nothing
            from ghostcursor.workspace import guides

            if action == "guide_import":
                return {"name": guides.import_text(body.get("text"))}
            return {"deleted": guides.delete_guide(str(body.get("name", "")))}
        if action == "skill_delete":
            from ghostcursor.workspace import task_skills

            task_skills.delete_skill(str(body.get("name", "")), dest_dir=self.skills_dir)
            return {}
        if action == "rate_step":  # the person's verdict on the pointer shown
            verdict = str(body.get("verdict", ""))
            if verdict not in ("right", "wrong"):
                raise ValueError("verdict is right or wrong")
            if self.busy != "Guiding":
                raise ValueError("nothing is being shown right now")
            self._rating = verdict
            return {}
        if action == "teach_ratings":
            from ghostcursor.harness import ratings

            return {"apps": ratings.summary()}
        if action == "new_chat":
            ws.new_chat()
            return {}
        if action == "launch_code":
            return {"code": self.launch_code()}
        if action == "state":
            self.seen = time.monotonic()
            return self.state()
        if action == "signal":
            self.signal.set()
            return {}
        if action == "offer_file":  # from a second Orbyn started by the shell verb
            name, material = body.get("name"), body.get("material")
            if (
                not isinstance(name, str) or not isinstance(material, str)
                or not material.strip() or len(material) > MAX_FILE_CHARS
                or "\0" in material
            ):  # fmt: skip
                raise ValueError("choose a text file under 100,000 characters")
            self.offered_file = (" ".join(name.split())[:120] or "file", material)
            return {}
        if action == "take_offered_file":
            offered, self.offered_file = self.offered_file, None
            return {"name": offered[0], "material": offered[1]} if offered else {}
        if action in ("claude_answer", "claude_stop", "claude_close", "claude_window", "claude_say"):
            return self._claude_action(action, body)
        if action == "stop":
            self.stop.set()
            if self.claude is not None:
                self.claude.stop()
            if self._speaker is not None:
                self._speaker.stop()
            return {}
        if action == "job_start":
            question = body.get("question")
            if not isinstance(question, str):
                raise ValueError("ask a research question under 500 characters")
            kind = body.get("kind", "research")
            if not isinstance(kind, str):
                raise ValueError("unknown job kind")
            return {"id": self.start_research_job(question, kind=kind)}
        if action == "web_task_describe":
            from ghostcursor.harness import background

            url, goal = _web_task_args(body)
            code = secrets.token_urlsafe(16)
            with self._codes_lock:
                # The latest only; a monotonic clock, so a wall-clock jump cannot
                # stretch or cut the window (review of 4471644).
                self._web_codes = {code: (url, goal, time.monotonic() + self.WEB_APPROVAL_S)}
            return {"url": url, "text": background.describe(goal, url), "code": code}
        if action == "web_task":
            # D202: only the person's approval of exactly this task starts it.
            url, goal = _web_task_args(body)
            if body.get("approved") is not True:
                raise PermissionError("approve this web task first")
            if self.busy:  # refuse before the approval is used up
                raise ValueError(f"busy: {self.busy}")
            with self._codes_lock:  # exactly the text shown, once, within the window
                shown = self._web_codes.pop(str(body.get("code")), None)
            if shown is None or shown[:2] != (url, goal) or shown[2] < time.monotonic():
                raise PermissionError("that approval does not match what was shown; start again")
            self.start_web_task(goal, url)
            return {}
        if action == "job_cancel":
            if body.get("id") != self.background_id or not self.background_id:
                raise ValueError("no such running job")
            self.stop.set()
            return {}
        if action == "job_delete":
            jid = body.get("id")
            with self._job_lock:
                row = next(
                    (item for item in self.background_jobs if item["id"] == jid), None
                )
                if row is None or row["state"] == "running":
                    raise ValueError("no such finished job")
                self.background_jobs.remove(row)
                self._save_background_jobs()
            return {}
        if action in ("job_pin", "job_archive"):
            field = "pinned" if action == "job_pin" else "archived"
            jid, selected = body.get("id"), body.get(field)
            if not isinstance(selected, bool):
                raise ValueError(
                    "choose whether to "
                    + ("keep" if field == "pinned" else "archive")
                    + " the result"
                )
            with self._job_lock:
                row = next(
                    (item for item in self.background_jobs if item["id"] == jid), None
                )
                if row is None or row["state"] not in ("finished", "stopped") or not row["answer"]:
                    raise ValueError("no such finished result")
                if self.job_path is None:
                    raise ValueError("job inbox is unavailable")
                if (
                    field == "pinned"
                    and selected
                    and not row[field]
                    and sum(job["pinned"] for job in self.background_jobs) >= 5
                ):
                    raise ValueError("keep at most five results")
                previous = row[field]
                row[field] = selected
                self._save_background_jobs()
                if self.job_path is None:
                    row[field] = previous
                    raise ValueError("job inbox could not be saved")
            return {}
        if action == "idea_dismiss":
            key = body.get("key")
            if not isinstance(key, str) or not key or len(key) > 300:
                raise ValueError("no such idea")
            dismissed = self._dismissed_ideas()
            dismissed.add(key)
            self._ideas_path().parent.mkdir(parents=True, exist_ok=True)
            self._ideas_path().write_text(json.dumps(sorted(dismissed)[-500:]), encoding="utf-8")
            with self._ideas_lock:
                self.ideas = [i for i in self.ideas if i["key"] != key]
            return {}
        if action == "routine_dismiss":
            question = body.get("question")
            if isinstance(question, str):
                self.dismissed_suggestions.add(question[:500])
            return {}
        if action == "routine_create":
            question, cadence = body.get("question"), body.get("cadence")
            if not isinstance(question, str) or cadence not in ROUTINE_SECONDS:
                raise ValueError("choose a research question and schedule")
            question = " ".join(question.split())
            if not question or len(question) > 500 or "\0" in question:
                raise ValueError("ask a research question under 500 characters")
            question = redact.scrub(question)[0][:500]
            with self._job_lock:
                if len(self.routines) >= 20:
                    raise ValueError("this workspace already has 20 routines")
                item = {
                    "id": secrets.token_hex(8),
                    "question": question,
                    "cadence": cadence,
                    "next_due": next_due(cadence, self.clock()),
                    "enabled": True,
                }
                self.routines.append(item)
                if not self._save_routines():
                    self.routines.remove(item)
                    raise ValueError("routine could not be saved")
            return {"id": item["id"]}
        if action in (
            "routine_pause",
            "routine_resume",
            "routine_delete",
            "routine_run",
        ):
            with self._job_lock:
                item = next(
                    (row for row in self.routines if row["id"] == body.get("id")), None
                )
                if item is None:
                    raise ValueError("no such routine")
                previous = dict(item)
                if action == "routine_delete":
                    self.routines.remove(item)
                elif action == "routine_pause":
                    item["enabled"] = False
                elif action == "routine_resume":
                    item["enabled"] = True
                    item["next_due"] = next_due(item["cadence"], self.clock())
                else:
                    return {
                        "id": self.start_research_job(
                            item["question"], routine=item["id"]
                        )
                    }
                if not self._save_routines():
                    if action == "routine_delete":
                        self.routines.append(item)
                    else:
                        item.update(previous)
                    raise ValueError("routine change could not be saved")
            return {}
        if action == "quit":
            self.quit_requested.set()
            self.stop.set()
            return {}
        if action == "github_connect":
            return {"login": self.github.connect(body.get("token"))}
        if action == "github_disconnect":
            self.github.disconnect()
            return {}
        if action == "github_repos":
            return {"repos": self.github.repos()}
        if action == "github_issues":
            name = body.get("name")
            if not isinstance(name, str):
                raise ValueError("choose a repository")
            return {"issues": self.github.issues(name)}
        if action in CONNECTOR_ACTIONS:  # read-only calendar/mail, never to a model
            from ghostcursor.workspace import connectors

            def words(key: str) -> str:
                value = body.get(key, "")
                return value if isinstance(value, str) else ""

            if action == "calendar_connect":
                return {"events": connectors.connect_calendar(words("url"))}
            if action == "mail_connect":
                connectors.connect_mail(words("host"), words("user"), words("password"))
                return {}
            if action == "calendar_disconnect":
                connectors.disconnect_calendar()
                return {}
            if action == "mail_disconnect":
                connectors.disconnect_mail()
                return {}
            if action == "calendar_agenda":
                days = body.get("days", 1)
                return {
                    "events": connectors.agenda(
                        days=days if isinstance(days, int) else 1
                    )
                }
            if action == "mail_to_brain":  # one picked message -> candidate facts
                if ws.knowledge is None:
                    raise ValueError("no Company Brain")
                from ghostcursor.workspace.knowledge import chunk_document

                subject, text = connectors.message_text(
                    str(body.get("id") or ""), str(body.get("subject") or "")
                )
                did = [
                    result
                    for result, _fid in ws.knowledge.ingest(
                        chunk_document(text),
                        source=("mail: " + subject)[:120],
                        scope=ws.kb_scope,
                        episode=text,
                    )
                ]
                return {"added": did.count("added"), "duplicates": did.count("duplicate")}
            return {"mail": connectors.unread()}
        if action == "autostart":  # start with Windows: a Startup shortcut, the person's choice
            set_autostart(body.get("on") is True)
            return {"on": autostart_on()}
        if action == "companion_idle":  # Orbyn's face beside the pointer
            self.companion_idle = body.get("on") is True
            settings.set_companion_idle(self.companion_idle)
            return {}
        if action == "crash_reports":  # the person's own opt-in (D191)
            settings.set_crash_reports(body.get("on") is True)
            return {}
        if action == "egress_log":  # the receipt: what left, never its content
            from ghostcursor.providers import gateway as gateway_mod

            rows = []
            try:
                log = getattr(ws.gateway, "log_path", None)
                lines = _tail_lines(log or gateway_mod._default_log_path(), 200)
            except OSError:
                lines = []
            for line in reversed(lines):
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(row, dict):
                    continue
                images, hidden = row.get("images"), row.get("hidden")
                at, scrubbed = row.get("at"), row.get("scrubbed")
                rows.append(
                    {
                        "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
                        "local": row.get("provider") in policy.LOCAL_PROVIDERS,
                        # None: an older line that did not record it.
                        "scrubbed": scrubbed if isinstance(scrubbed, bool) else None,
                        "provider": str(row.get("provider"))[:40],
                        "model": str(row.get("model"))[:80],
                        "failed": bool(row.get("failure")),
                        "images": images if isinstance(images, int) else 0,
                        # None: written before counts were kept, or the Jev
                        # channel, whose scrub keeps no count.
                        "hidden": hidden if isinstance(hidden, int) else None,
                    }
                )
                if len(rows) == 20:
                    break
            # Web searches and page reads, from the audit log (events only).
            from ghostcursor import audit

            audit.flush()
            try:
                events = _tail_lines(audit.default_path(), 400)
            except OSError:
                events = []
            for line in events:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(row, dict)
                    and row.get("event") == "egress"
                    and row.get("provider") in ("web", "tavily", "duckduckgo", "agents", "updates")
                ):
                    at = row.get("at")
                    rows.append(
                        {
                            "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else None,
                            "web": {"web": "page", "agents": "agent", "updates": "update"}.get(row["provider"], "search"),
                            "provider": row["provider"],
                            "failed": bool(row.get("failure")),
                        }
                    )
            rows.sort(key=lambda r: r["at"] or 0, reverse=True)
            return {"requests": rows[:20]}
        if action == "private_terms":  # the person's own list; local only
            terms = body.get("terms")
            if not isinstance(terms, list) or not all(
                isinstance(t, str) for t in terms
            ):
                raise ValueError("terms must be a list of words")
            settings.set_private_terms(terms)
            return {"kept": len(settings.own_private_terms())}
        if action == "redact_preview":  # what a cloud model would get; nothing is sent
            text = body.get("text")
            if not isinstance(text, str) or len(text) > 20_000:
                raise ValueError("text must be at most 20,000 characters")
            shown, hidden = redact.scrub(text, terms=settings.private_terms())
            # Rule 7: with hiding off the text would go as typed; say so.
            return {
                "text": shown,
                "hidden": len(hidden),
                "on": policy.redact_egress() or settings.redact_egress(),
            }
        if action == "keep_secrets_hidden":  # only a literal true turns it on
            settings.set_keep_secrets_hidden(body.get("on") is True)
            return {}
        if action == "redact_egress":  # the person can add, never lower
            # Only an explicit false turns it off; anything else keeps it on.
            settings.set_redact_egress(body.get("on") is not False)
            return {}
        if action == "check_update":  # one public read, only when pressed
            from ghostcursor import updates

            return updates.check()
        if action in ("agent_goal_use", "agent_goal_dismiss"):
            from ghostcursor.workspace import agent_inbox

            sid = body.get("id")
            if not isinstance(sid, str) or not sid.isalnum() or len(sid) > 32:
                raise ValueError("choose a suggestion")
            found = agent_inbox.take(sid)
            if found is None:
                raise ValueError("that suggestion is gone")
            # The goal goes to the message box only; the person reads and sends it.
            return {"goal": found["goal"]} if action == "agent_goal_use" else {}
        if action == "agent_access":  # opt-in; anything but true is off
            settings.set_agent_access(body.get("on") is True)
            return {}
        if action == "local_only":  # the person's own air gap (only lowers)
            if not isinstance(body.get("on"), bool):
                # Never switched off by a malformed request.
                raise ValueError("on must be true or false")
            settings.set_local_only(body["on"])
            if body["on"]:
                self._end_claude()  # it sends code to Anthropic
            return {}
        if action == "company_gateway":  # the person's own opt-in (D187)
            settings.set_company_gateway(body.get("on") is True)
            return {}
        if action == "vision":
            # The user's own switch (D179); read when the next Teach starts.
            settings.set_jev_vision(body.get("on") is True)
            return {}
        if action == "accounts":  # presence only, never a key (D182)
            from ghostcursor.providers import chatgpt, clients, keys

            return {
                "chatgpt": chatgpt.signed_in(chatgpt.load()),
                "keys": {name: keys.get_key(name) is not None for name in clients.BYOK},
            }
        if action in ("key_set", "key_clear"):
            from ghostcursor.providers import clients, keys

            name = str(body.get("name", ""))
            if name not in clients.BYOK:
                raise ValueError("unknown provider")
            if action == "key_clear":
                keys.delete_key(name)
                return {}
            key = str(body.get("key", "")).strip()
            if not 8 <= len(key) <= 400 or any(c.isspace() for c in key):
                raise ValueError("that does not look like an API key")
            keys.set_key(name, key)
            return {}
        if action == "chatgpt_sign_out":
            from ghostcursor.providers import chatgpt

            chatgpt.sign_out()
            return {}
        if action == "know_list":  # Company Brain review panel (D186)
            if ws.knowledge is None:
                return {"facts": []}
            status = body.get("status") or None
            now = ws.knowledge.clock()
            return {
                "facts": [
                    {
                        "fid": f.fid,
                        "text": f.text,
                        "status": f.status,
                        "source": f.source,
                        "superseded_by": f.superseded_by,
                        "expired": f.stale(now),  # past valid_until: no longer true
                        "sensitive": f.sensitivity == "sensitive",
                    }
                    for f in ws.knowledge.list(scope=ws.kb_scope, status=status)
                ]
            }
        if action == "know_edges":  # Context Graph relationships for the panel
            if ws.knowledge is None:
                return {"edges": []}
            now = ws.knowledge.clock()
            return {
                "edges": [
                    {
                        "eid": e.eid,
                        "subject": e.subject,
                        "predicate": e.predicate,
                        "object": e.object,
                        "source": e.source,
                        "status": e.status,
                        "expired": e.expired(now),
                        "sensitive": e.sensitivity == "sensitive",
                    }
                    for e in ws.knowledge.list_edges(scope=ws.kb_scope)
                ]
            }
        if action in ("know_review_edge", "know_expire_edge"):
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            eid = _whole(body.get("eid"))
            if ws.knowledge.edge(eid) is None:
                raise ValueError("no such edge")
            meth = "review_edge" if action == "know_review_edge" else "expire_edge"
            getattr(ws.knowledge, meth)(eid)
            return {"status": ws.knowledge.edge(eid).status}
        if action in ("know_classify", "know_classify_edge"):
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            sens = "sensitive" if body.get("sensitive") else "normal"
            if action == "know_classify_edge":
                eid = _whole(body.get("eid"))
                if ws.knowledge.edge(eid) is None:
                    raise ValueError("no such edge")
                ws.knowledge.classify_edge(eid, sens)
                return {"sensitive": ws.knowledge.edge(eid).sensitivity == "sensitive"}
            fid = _whole(body.get("fid"))
            if ws.knowledge.get(fid) is None:
                raise ValueError("no such fact")
            ws.knowledge.classify(fid, sens)
            return {"sensitive": ws.knowledge.get(fid).sensitivity == "sensitive"}
        if action in (
            "know_review",
            "know_approve",
            "know_retire",
            "know_verify",
            "know_expire",
        ):
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            fid = _whole(body.get("fid"))
            if ws.knowledge.get(fid) is None:
                raise ValueError("no such fact")
            getattr(ws.knowledge, action.split("_")[1])(fid)
            return {"status": ws.knowledge.get(fid).status}
        if action == "know_add":  # GUI capture: one action to note a fact (D186)
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            t = " ".join(str(body.get("text") or "").split())
            if not t:
                raise ValueError("nothing to add")
            if len(t) > ws.MAX_CLIP_CHARS:
                raise ValueError(
                    "that is too long for one fact; save it to a file and "
                    "use Add from file instead"
                )
            # The same words again are not a second fact to review. Exact match
            # only: a near match may be a correction ("is" against "is not").
            source = str(body.get("source") or "note").strip() or "note"
            stored = redact.scrub(t, redact.SECRETS)[0].casefold()
            for old in ws.knowledge.list(scope=ws.kb_scope):
                if old.status not in ("retired", "superseded") and old.text.casefold() == stored:
                    ws.knowledge.tighten(old.fid, source)  # never loosens
                    return {"fid": old.fid, "status": old.status, "duplicate": True}
            f = ws.knowledge.add_candidate(
                t,
                source=source,
                scope=ws.kb_scope,
            )
            # candidate until reviewed
            return {"fid": f.fid, "status": f.status, "duplicate": False}
        if action == "know_extract":  # facts pulled by the LOCAL model, as candidates
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            material = body.get("material")
            if (
                not isinstance(material, str)
                or not material.strip()
                or len(material) > 20_000
                or "\0" in material
            ):
                raise ValueError("choose a text file under 20,000 characters")
            from ghostcursor.providers.errors import ProviderError

            name = " ".join(str(body.get("name") or "").split())[:120] or "document"
            try:
                # On the worker under the one-job claim (a second click is
                # refused, not stacked) and stoppable from the page.
                facts = self.run(
                    "Extracting facts",
                    lambda: ws.gateway.extract_facts(
                        name, material, cancelled=self.stop.is_set
                    ),
                )
            except ProviderError:
                raise ValueError(
                    "no model on this computer answered: start Ollama, or use Add from file"
                ) from None
            did = [
                result
                for result, _fid in ws.knowledge.ingest(
                    list(facts), source=("extracted: " + name)[:120], scope=ws.kb_scope, episode=material
                )
            ]
            return {"added": did.count("added"), "duplicate": did.count("duplicate"), "found": len(facts)}
        if action == "know_ingest":  # the page's /know ingest: a document's passages
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            material = body.get("material")
            if (
                not isinstance(material, str)
                or not material.strip()
                or len(material) > MAX_FILE_CHARS
                or "\0" in material
            ):
                raise ValueError("choose a text file under 100,000 characters")
            from ghostcursor.workspace.knowledge import chunk_document, chunk_export

            name = " ".join(str(body.get("name") or "").split())[:120] or "document"
            exported = chunk_export(name, material)  # a ticket or CRM export
            did = [
                action
                for action, _fid in ws.knowledge.ingest(
                    chunk_document(material) if exported is None else exported,
                    source=name,
                    scope=ws.kb_scope,
                )
            ]  # candidates only: nothing is usable, or sent, until reviewed
            return {"added": did.count("added"), "duplicate": did.count("duplicate")}
        if action == "know_relate":  # GUI: add a relationship (candidate edge)
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            s = " ".join(str(body.get("subject") or "").split())
            p = " ".join(str(body.get("predicate") or "").split())
            o = " ".join(str(body.get("object") or "").split())
            if not (s and p and o):
                raise ValueError("need subject, predicate and object")
            if max(len(s), len(p), len(o)) > 200:
                raise ValueError("keep each part of a link under 200 characters")
            known = {e.eid for e in ws.knowledge.list_edges(scope=ws.kb_scope)}
            e = ws.knowledge.relate(
                s,
                p,
                o,
                source=str(body.get("source") or "note").strip() or "note",
                scope=ws.kb_scope,
                sensitivity="sensitive" if body.get("sensitive") else "normal",
            )
            # candidate until reviewed
            return {"eid": e.eid, "status": e.status, "duplicate": e.eid in known}
        if action == "know_private_source":  # register/list private sources (D186)
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            pat = " ".join(str(body.get("pattern") or "").split())
            if pat and body.get("remove"):
                ws.knowledge.unmark_source_sensitive(pat)
            elif pat:
                ws.knowledge.mark_source_sensitive(pat)
            return {
                "patterns": ws.knowledge.sensitive_sources(),
                "private_by_default": ws.knowledge.private_by_default(),
            }
        if action == "know_private_default":  # deny-on-unknown posture (D186)
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            if "on" in body:
                ws.knowledge.set_private_by_default(bool(body.get("on")))
            return {"private_by_default": ws.knowledge.private_by_default()}
        if action == "know_clip":  # GUI capture of the clipboard (owner-initiated)
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            return {"result": ws.clip_to_brain()}
        if action == "doctor":  # readiness self-check as JSON (agent-reach idea)
            from ghostcursor import doctor

            return {
                "checks": [
                    {"name": c.name, "ready": c.ready, "hint": c.hint}
                    for c in doctor.checks()
                ]
            }
        if action == "know_aging":  # usable facts nobody re-verified lately (D186)
            if ws.knowledge is None:
                return {"aging": []}
            return {
                "aging": [
                    {"fid": f.fid, "text": f.text}
                    for f in ws.knowledge.aging(ws.kb_scope)
                ]
            }
        if action == "know_export":  # readable Brain export to Downloads (D186)
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            md = ws.knowledge.export_markdown(ws.kb_scope)
            out = _fresh(self.downloads, f"{_shown_scope(ws.kb_scope)}.company-brain", ".md")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(md, encoding="utf-8", newline="\n")
            return {"path": str(out)}
        if action in ("skills_export", "evals_export", "training_export"):
            # Files meant to be handed to another agent or a model team
            # (YC S26 "Company Brain", W27 "Own Your Intelligence"): what
            # is reviewed and not private, always scrubbed, private words too.
            from ghostcursor.workspace import task_skills

            hide = lambda text: redact.scrub(text, terms=settings.private_terms())[0]
            flows = []
            for name in task_skills.list_skills(dest_dir=self.skills_dir):
                try:
                    plan = task_skills.load_skill(name, dest_dir=self.skills_dir)
                except Exception:  # a hand-edited file out of schema
                    continue
                if plan is not None:  # the name is content too
                    flows.append(
                        (hide(name.replace("-", " ")), [hide(s.instruction) for s in plan.steps])
                    )
            self.downloads.mkdir(parents=True, exist_ok=True)
            if action == "training_export":  # the same workflows, to teach a model
                if not flows:
                    raise ValueError("save a workflow first; each one becomes an example")
                out = _fresh(self.downloads, f"{_shown_scope(ws.kb_scope)}.orbyn-training", ".jsonl")
                lines = [
                    json.dumps(
                        {
                            "messages": [
                                {"role": "user", "content": f"How do I {name}?"},
                                {
                                    "role": "assistant",
                                    "content": "\n".join(f"{n}. {s}" for n, s in enumerate(steps, 1)),
                                },
                            ]
                        },
                        ensure_ascii=False,
                    )
                    for name, steps in flows
                ]
                out.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
                return {"path": str(out), "examples": len(flows)}
            if action == "evals_export":
                if not flows:
                    raise ValueError("save a workflow first; each one becomes a test case")
                out = _fresh(self.downloads, f"{_shown_scope(ws.kb_scope)}.orbyn-evals", ".jsonl")
                out.write_text(
                    "".join(
                        json.dumps(
                            {
                                "id": name,
                                "input": "How do I " + name + "?",
                                "expected_steps": steps,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                        for name, steps in flows
                    ),
                    encoding="utf-8",
                    newline="\n",
                )
                return {"path": str(out), "cases": len(flows)}
            facts = (
                ws.knowledge.export_scope(ws.kb_scope)["facts"]
                if ws.knowledge is not None
                else []
            )
            if not facts and not flows:
                raise ValueError("nothing to export yet: review a fact or save a workflow")
            lines = [
                "---",
                f"name: orbyn-{re.sub(r'[^a-z0-9]+', '-', _shown_scope(ws.kb_scope).lower()).strip('-') or 'default'}",
                "description: How this team works. Reviewed facts and step-by-step "
                "workflows exported from Orbyn. Use it before answering or acting on "
                "this team's processes.",
                "---",
                "",
                "# What we know",
                "",
                *[f"- {hide(f['text'])} (source: {hide(f['source'])})" for f in facts],
                *([] if facts else ["_(no reviewed facts yet)_"]),
                "",
                "# Workflows",
                "",
            ]
            for name, steps in flows:
                lines += [f"## {name}", "", *[f"{n}. {s}" for n, s in enumerate(steps, 1)], ""]
            if not flows:
                lines.append("_(no saved workflows yet)_")
            out = _fresh(self.downloads, f"{_shown_scope(ws.kb_scope)}.orbyn-skills", ".md")
            out.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8", newline="\n")
            return {"path": str(out), "facts": len(facts), "workflows": len(flows)}
        if action == "evals_run":  # how well does each model know these workflows?
            return {"text": self.run("Testing a model", self._test_models)}
        if action == "audit_summary":  # is the record intact, and what is in it
            from ghostcursor import audit

            intact, lines_read, broken = audit.verify()
            since, events, sent = time.time() - 30 * 86400, {}, {}
            oldest = None  # how far back the record goes (log-keeping rules ask)
            try:
                raw = audit.default_path().read_text(encoding="utf-8").splitlines()
            except OSError:
                raw = []
            for line in raw:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                at = row.get("at") if isinstance(row, dict) else None
                if isinstance(at, (int, float)) and not isinstance(at, bool):
                    oldest = at if oldest is None else min(oldest, at)
                if isinstance(at, (int, float)) and at >= since:
                    name = str(row.get("event"))[:40]
                    events[name] = events.get(name, 0) + 1
                    if name == "egress":
                        to = str(row.get("provider"))[:40]
                        sent[to] = sent.get(to, 0) + 1
            return {
                "intact": intact,
                "lines": lines_read,
                "broken_at": broken,
                "days": 30,
                "oldest": oldest,
                "events": events,
                "sent": sent,
            }
        if action == "audit_recent":  # "What Orbyn did", as plain sentences
            from ghostcursor import audit

            return {"entries": audit.recent(30)}
        if action == "audit_export":  # a copy for an auditor, verified
            from ghostcursor import audit

            out = _fresh(self.downloads, "orbyn-audit", ".jsonl")
            intact, lines_read, _ = audit.export(out)
            return {"path": str(out), "intact": intact, "lines": lines_read}
        if action == "know_conflicts":
            if ws.knowledge is None:
                return {"conflicts": []}
            return {
                "conflicts": [
                    {
                        "a": {"fid": a.fid, "text": a.text},
                        "b": {"fid": b.fid, "text": b.text},
                    }
                    for a, b in ws.knowledge.conflicts(ws.kb_scope)
                ]
            }
        if action == "know_reworded":  # the person asks; reviewed, open facts go to Jev
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            pairs, asked = self.run(
                "Comparing facts", lambda: ws.reworded_conflicts(cancelled=self.stop.is_set)
            )
            return {
                "asked": asked,
                "conflicts": [
                    {"a": {"fid": a.fid, "text": a.text}, "b": {"fid": b.fid, "text": b.text}}
                    for a, b in pairs
                ],
            }
        if action == "stats":
            # Local counts only, so it never waits for (or blocks) the worker;
            # its own connection, as the worker's belongs to the worker thread.
            from ghostcursor.workspace.brain import Brain
            from ghostcursor.workspace.research import _trace_path
            from ghostcursor.workspace.session import measures

            brain = Brain(ws.brain.path)
            try:
                return measures(brain, ws.root, _trace_path())
            finally:
                brain.close()
        if action == "reading":  # how far a scan is, and the page's Stop for it
            pages, stop = self.readings.get(str(body.get("reading"))[:40], ((0, 0), None))
            if stop is not None and body.get("stop") is True:
                stop.set()
            return {"page": pages[0], "pages": pages[1]}
        if self.busy:
            raise ValueError(f"busy: {self.busy}")
        if action == "chatgpt_sign_in":
            from ghostcursor.providers import chatgpt

            self.run("Signing in", lambda: chatgpt.sign_in(cancelled=self.stop.is_set))
            return {}
        if action == "windows":
            from ghostcursor.harness.binding import bindable_windows

            self.windows = [
                w for w in bindable_windows() if not w.title.startswith(APP_TITLE)
            ]
            return {
                "windows": [
                    {"n": n, "app": w.executable, "title": w.title[:80]}
                    for n, w in enumerate(self.windows)
                ],
                "open": self._to_open(),
            }
        # Read-only actions above return before here and keep the offer;
        # anything that changes state belongs below this line.
        offered, about = ws.suggestion, self.offer_about
        ws.suggestion = self.offer_about = ""  # a suggestion is for the message just answered
        if action == "say":
            if not text:
                raise ValueError("say something")
            if offered and about and _plain_yes(text):
                # Orbyn asked "Want me to ...?" in chat; a plain yes starts
                # that job for the message it was asked on, once.
                ws._say("user", text)  # the yes shows, so the job has a cause
                if offered != "research":
                    ws.work_on(about)  # its own message, not the chat's first
                if offered == "research":
                    answer = self.run("Researching", lambda: ws.research(about, cancelled=self.stop.is_set))
                    return {"answer": answer, "did": "research"}
                # A plan is only drafted here; Guide me / Do it for me and
                # their approval still come after (rule 2).
                if offered == "ideate" and self.run("Suggesting ways", lambda: ws.ideate(cancelled=self.stop.is_set)):
                    return {"did": "ideate"}
                ws.opening = self._to_open()
                if offered == "plan" and self.run("Planning", lambda: ws.make_plan(cancelled=self.stop.is_set)) is not None:
                    return {"did": "plan"}
                raise ValueError("Nothing came back: the model is not available.")
            if (did := self._command(text, spoken=body.get("spoken") is True)) is not None:
                return did
            if (web := _LOOK_UP.match(text)):
                answer = self.run("Researching", lambda: ws.research(web["q"], cancelled=self.stop.is_set))
                self.speak(answer.split("\nSources:")[0])
                return {"reply": answer, "did": "research"}
            reply = self.run("Thinking", lambda: ws.discuss(text, cancelled=self.stop.is_set))
            if reply.rstrip().endswith("?") or (
                ws.suggestion == "research" and "http" in reply
            ):
                # The reply asks its own question (two would make "yes"
                # ambiguous), or already gives web sources.
                ws.suggestion = ""
            if ws.suggestion:
                self.offer_about = text
            self.speak(reply)
            return {"reply": reply}
        if action == "research":
            if not text:
                raise ValueError("ask a question")
            return {"answer": self.run("Researching", lambda: ws.research(text, cancelled=self.stop.is_set))}
        if action == "plan_from_video":  # a tutorial the person plays becomes the plan
            if not _voice_ready():
                raise ValueError("Follow a video needs voice, which is not part of this build of Orbyn.")
            note = str(body.get("note", ""))[:300]
            steps = self.run("Hearing the video", lambda: self._from_video(note))
            return {"steps": steps, "from": "the video you played"}
        if action == "plan_from_guide":  # a how-to becomes the plan (D193 harness)
            from ghostcursor.workspace import research

            note = str(body.get("note", ""))[:300]
            if body.get("url"):
                page = self.handle("read_link", {"url": body.get("url")})
                material, source = page["material"], page["name"]
            else:
                material = str(body.get("material", ""))
                source = "pasted steps"  # fixed words: it becomes part of the goal
                if not material.strip() or len(material) > MAX_FILE_CHARS:
                    raise ValueError("paste the steps, or a web address that starts with https://")
            plan = self.run("Planning", lambda: ws.plan_from_guide(material, source, note, cancelled=self.stop.is_set))
            if plan is None:
                raise ValueError("No plan: the model is not available.")
            return {"steps": len(plan.steps), "from": source}
        if action == "read_link":  # one page the person named; read-only
            from urllib.parse import urlsplit

            from ghostcursor.workspace import research

            url = body.get("url")
            if (
                not isinstance(url, str)
                or not url.startswith("https://")
                or len(url) > 2000
                or any(c.isspace() or ord(c) < 32 for c in url)
            ):
                raise ValueError("paste a web address that starts with https://")
            if redact.scrub(url, redact.SECRETS)[0] != url:
                # The address itself is sent to that site: no key rides in it.
                raise ValueError("that address holds a key or number; remove it")
            return {
                "name": (urlsplit(url).hostname or "web page")[:120],
                "material": research.read_page(url),
                "link": True,
            }
        if action.startswith("mcp_"):  # D197: tools the person adds and runs themself
            return self._mcp(action, body)
        if action == "ask_file":
            material = body.get("material")
            if not isinstance(body.get("text"), str) or not text or len(text) > 500:
                raise ValueError("ask a question under 500 characters")
            # Larger files are fine: ws.ask sends only the passages that match.
            if (
                not isinstance(material, str)
                or not material.strip()
                or len(material) > MAX_FILE_CHARS
                or "\0" in material
            ):
                raise ValueError("choose a text file under 100,000 characters")
            answer = self.run(
                "Asking file",
                lambda: ws.ask(text, material, cancelled=self.stop.is_set),
            )
            return {"answer": answer, "sent": ws.last_sent}
        if action == "file_text":  # a PDF or Word file the person chose, read here
            import base64
            import binascii

            from ghostcursor.workspace import documents

            if self.busy:  # never beside a run that ESC must be able to stop
                raise ValueError("Orbyn is busy; choose the file when it is done")
            try:
                data = base64.b64decode(str(body.get("data", "")), validate=True)
            except (binascii.Error, ValueError):
                raise ValueError("that file could not be read") from None
            name = str(body.get("name", ""))
            stop, pages = threading.Event(), [0, 0]
            rid = str(body.get("reading") or secrets.token_hex(8))[:40]
            self.readings[rid] = (pages, stop)
            try:
                text = documents.text_of(
                    name, data, cancelled=stop.is_set,
                    progress=lambda page, of: pages.__setitem__(slice(None), (page, of)),
                )  # fmt: skip
            finally:
                self.readings.pop(rid, None)
            return {"material": text}
        if action == "tools_list":  # the Work tab's More tools
            from ghostcursor.workspace import decide, worksheets

            rows = [
                {"key": key, "title": title, "about": about, "fields": fields, "example": example}
                for key, (title, about, fields, example, _) in worksheets.TOOLS.items()
            ]
            rows += [
                {
                    "key": "compare",
                    "title": "Compare documents",
                    "about": "Do these papers agree with each other? Choose 2 to 6. "
                    "Their text may go to your model provider; private numbers are hidden and not compared.",
                    "fields": [["facts", "Facts to compare", "name, date, amount"]],
                    "example": "",
                    "files": True,
                },
                {
                    "key": "decide",
                    "title": "Decide from examples",
                    "about": "Sort new items the way you sorted old ones, on this computer (Ollama). "
                    "Rows with a label teach it; rows without one are decided.",
                    "fields": [],
                    "example": decide.EXAMPLE,
                },
            ]
            return {"tools": rows}
        if action == "tool_run":
            from ghostcursor.workspace import decide, packet, worksheets

            key, material = str(body.get("key", "")), body.get("material")
            material = material if isinstance(material, str) else ""
            fields = body.get("fields") if isinstance(body.get("fields"), dict) else {}
            if key == "decide":
                return {
                    "markdown": self.run(
                        "Deciding", lambda: decide.decide(material, cancelled=self.stop.is_set)
                    )
                }
            if key == "compare":
                docs = body.get("docs") if isinstance(body.get("docs"), list) else []
                if not all(
                    isinstance(d, dict) and isinstance(d.get("material"), str) and "\0" not in d["material"]
                    for d in docs
                ):
                    raise ValueError("choose documents with text in them")
                pairs = [(str(d.get("name", ""))[:80], d["material"]) for d in docs]
                facts = packet.parse_facts(str(fields.get("facts", "")))
                return {
                    "markdown": self.run(
                        "Comparing documents",
                        lambda: self._answered(
                            lambda: packet.compare(
                                ws.gateway, pairs, facts, cancelled=self.stop.is_set, say=self.say
                            )
                        ),
                    )
                }
            return {"markdown": worksheets.run(key, fields, material)}
        if action == "check_rules":  # the team's reviewed rules, to start a checklist
            if ws.knowledge is None:
                raise ValueError("no Company Brain")
            from ghostcursor.workspace import casecheck

            # As for a shared export: reviewed, current, never sensitive.
            rules = [
                f["text"]
                for scope in dict.fromkeys((ws.kb_scope, "team"))
                for f in ws.knowledge.export_scope(scope, private_words=False)["facts"]
            ]
            rules = [" ".join(r.split()) for r in rules]
            # Not the long ones, nor one with a hidden value: a placeholder
            # here would not mean the same as one in the document.
            return {
                "rules": [
                    r
                    for r in rules
                    if len(r) <= casecheck.MAX_RULE_CHARS and not re.search(r"\[[A-Z]+_\d+\]", r)
                ]
            }
        if action == "check_document":  # a document against a checklist: a draft to confirm
            from ghostcursor.workspace import casecheck

            material = body.get("material")
            if not isinstance(material, str) or "\0" in material:
                raise ValueError("choose a document with text in it")
            rules = casecheck.parse_rules(str(body.get("rules", "")))
            findings = self.run(
                "Checking a document",
                lambda: self._answered(
                    lambda: casecheck.check(
                        ws.gateway, material, rules, cancelled=self.stop.is_set, say=self.say
                    )
                ),
            )
            name = str(body.get("name", ""))[:120]
            return {
                "findings": [asdict(f) for f in findings],
                "markdown": casecheck.report(name, findings),
            }
        if action == "rewrite":  # a draft in the person's own voice
            from ghostcursor.workspace import writing

            draft, sample = str(body.get("draft", "")), str(body.get("sample", ""))
            made = self.run(
                "Rewriting",
                lambda: self._answered(
                    lambda: writing.rewrite(
                        ws.gateway, draft, sample, cancelled=self.stop.is_set
                    )
                ),
            )
            return {"text": made.text, "warnings": list(made.warnings)}
        if action == "job_ask":
            question, jid = body.get("text"), body.get("id")
            if (
                not isinstance(question, str)
                or not question.strip()
                or len(question) > 500
                or "\0" in question
            ):
                raise ValueError("ask a question under 500 characters")
            with self._job_lock:
                row = next(
                    (item for item in self.background_jobs if item["id"] == jid), None
                )
                if row is None or row["state"] not in ("finished", "stopped") or not row["answer"]:
                    raise ValueError("no such finished result")
                material = row["answer"]  # ws.ask picks the matching passages
            answer = self.run(
                "Asking file",
                lambda: ws.ask(question, material, cancelled=self.stop.is_set),
            )
            return {"answer": answer, "sent": ws.last_sent}
        if action == "evidence":
            return {"text": ws.evidence(_whole(body.get("n")))}
        if action == "ideate":
            if not self.run("Suggesting ways", lambda: ws.ideate(cancelled=self.stop.is_set)):
                raise ValueError("No ideas: the model is not available.")
            return {}
        if action == "plan":
            idea = _whole(body.get("idea"))
            if text:  # Show me / Do it: the message is the goal, and the steps come at once
                did = self._command(text, do_it=True, guide=body.get("mode") == "guide")
                if did is not None:
                    return did
                ws._say("user", text)
                ws.work_on(text)
            ws.opening = self._to_open()
            plan = self.run("Planning", lambda: ws.make_plan(idea, cancelled=self.stop.is_set))
            if plan is None and text:  # in the chat, with Try again beside it
                ws._say("assistant", "(no reply: no model answered, so there are no steps yet)")
                return {"planned": False}
            if plan is None:
                raise ValueError("No plan: the model is not available.")
            return {"planned": True}
        if action.startswith("project"):  # D216: the person's own project folders
            return self._projects(action, body)
        if action == "chat_search":  # past chats on this computer; nothing leaves
            from ghostcursor.brief import search_briefs

            return {"hits": search_briefs(ws.root, text)}
        if action == "critique":  # a second opinion before Do it for me; never blocks
            return {"result": self.run("Getting a second opinion", ws.critique)}
        if action == "agent_create":  # D183: draft a reusable agent from a need
            if not text:
                raise ValueError("say what the agent should do")
            if not self.run("Designing the agent", lambda: ws.create_agent(text)):
                raise ValueError("No agent: the model is not available.")
            return {}
        if action == "agent_save":
            return {"name": self.run("Saving the agent", ws.save_agent).name}
        if action == "agent_use":
            name = str(body.get("name", ""))
            values = body.get("values") if isinstance(body.get("values"), dict) else {}
            return {
                "name": self.run(
                    "Starting the agent", lambda: ws.use_agent(name, values)
                ).name
            }
        if action == "agent_note":
            from ghostcursor.workspace import agents

            agents.add_note(ws.root, str(body.get("name", "")), text)
            return {}
        if action == "agent_delete":
            from ghostcursor.workspace import agents

            agents.delete(ws.root, str(body.get("name", "")))
            return {}
        if action in ("handoff_export", "handoff_import") and not settings.teamwork():
            raise ValueError("working with teammates is switched off (Settings, Setup)")
        if action == "handoff_export":
            from ghostcursor.workspace import handoff

            def save():
                text = handoff.export(ws, str(body.get("name", "")))
                out = _fresh(self.downloads, f"{ws.topic}.orbyn-handoff", ".json")
                out.write_text(text, encoding="utf-8", newline="\n")
                return str(out)

            return {"path": self.run("Handing off", save)}
        if action == "handoff_import":
            from ghostcursor.workspace import handoff

            data = str(body.get("data", ""))
            return {"from": self.run("Opening", lambda: handoff.receive(ws, data))}
        if action == "plan_edit":
            verb, args = (
                str(body.get("verb", "")),
                [str(a) for a in body.get("args", [])],
            )
            undoing = self._undo_plan is not None and ws.plan is self._undo_plan
            self.run("Editing plan", lambda: ws.edit_plan(verb, " ".join(args).split()))
            if undoing:  # still the undo, with one step changed
                self._undo_plan = ws.plan
            return {}
        if action == "point":
            hwnds = self.hwnds(body.get("windows", []))
            ref = self.run("Pointing", lambda: self._point(hwnds))
            if ref is None:
                raise ValueError("No point taken.")
            self.pending_point = ref
            return {"text": ref.as_text(), "alternatives": list(ref.alternatives)}
        if action == "point_keep":
            from ghostcursor.workspace.__main__ import confirm_reference

            ref, self.pending_point = self.pending_point, None
            if ref is None:
                raise ValueError("no point to keep")
            answer = str(body.get("answer", "x"))

            def keep():
                kept = confirm_reference(ref, answer)
                if kept is not None:
                    ws.point(kept)

            self.run("Saving point", keep)
            return {}
        if action in ("teach", "act"):
            from ghostcursor.workspace.__main__ import DEFAULT_ACT_DENY, teach_seconds

            step = _whole(body.get("step"))
            seconds = teach_seconds([str(body.get("seconds", 300))])
            if seconds is None:
                raise ValueError("seconds must be a number from 1 to 3600")
            if not ws.goal.strip():
                # A plan received from a teammate brings their goal only as
                # data; the goal Orbyn works toward is the person's own words.
                raise ValueError(
                    "Say in Chat what you want to get done first; then start this plan"
                )
            opening = str(body.get("open") or "")  # the app the card says it opens first
            hwnds = [] if opening else self.hwnds(body.get("windows", []))
            plan = ws.teach_plan(step)
            typed = [str(d) for d in body.get("deny", []) if str(d).strip()]
            # As the console: the active agent's list too, and never nothing.
            deny = list(dict.fromkeys([*ws.active_deny, *typed])) or list(
                DEFAULT_ACT_DENY
            )
            return {
                "result": self.run(
                    "Acting" if action == "act" else "Guiding",
                    lambda: self._teach(
                        step, plan, hwnds or [self._opened(opening)], seconds, action == "act", deny
                    ),
                )
            }
        if action == "voice":
            if not _voice_ready():
                raise ValueError("Voice is not part of this build of Orbyn.")
            draft = self.run("Listening", self._voice) or ""
            return {"draft": draft, "command": bool(self._commands(draft, do_it=True))}
        if action == "brain":
            return {"text": self.run("Brain", lambda: self._brain(body))}
        raise ValueError("unknown action")

    def _mcp(self, action: str, body: dict) -> dict:
        from ghostcursor.workspace import mcp_client

        name = str(body.get("name", ""))
        if action == "mcp_list":
            return {
                "servers": [
                    {"name": x["name"], "command": " ".join(x["command"])}
                    for x in mcp_client.servers()
                ],
                "why_not": mcp_client.why_not(),
            }
        if action == "mcp_add":
            mcp_client.add_server(name, str(body.get("command", "")))
            return {}
        if action == "mcp_remove":
            return {"removed": mcp_client.remove_server(name)}
        try:  # a tool's own failure is the person's to read, not a crash
            if action == "mcp_tools":
                return {"tools": self.run("Asking the tool server", lambda: mcp_client.list_tools(name, cancelled=self.stop.is_set))}
            if action == "mcp_call":
                args = body.get("arguments")
                if not isinstance(args, dict):
                    raise ValueError("the arguments must be a JSON object")
                tool = str(body.get("tool", ""))
                return {"text": self.run("Running a tool", lambda: mcp_client.call_tool(name, tool, args, cancelled=self.stop.is_set))}
        except (RuntimeError, TimeoutError, ConnectionError) as exc:
            raise ValueError(str(exc)[:300]) from exc
        raise ValueError(f"unknown action {action}")

    def _answered(self, fn):
        """FN's result, with a model failure said in plain words."""

        from ghostcursor.providers.errors import FailureKind, ProviderError
        from ghostcursor.workspace.session import why_unavailable

        try:
            return fn()
        except ProviderError as exc:
            if exc.kind is FailureKind.CANCELLED:
                raise ValueError("Stopped.") from None
            raise ValueError(f"No answer: {why_unavailable(exc)}") from None

    def _test_models(self) -> str:
        """This person's saved skills as test cases for the model on this
        computer and for the one that normally answers."""

        from ghostcursor import policy
        from ghostcursor.workspace import evals, task_skills

        cases = []
        for name in task_skills.list_skills(dest_dir=self.skills_dir):
            try:
                plan = task_skills.load_skill(name, dest_dir=self.skills_dir)
            except Exception:  # a hand-edited file out of schema
                continue
            if plan is not None:
                cases.append((name.replace("-", " "), [s.instruction for s in plan.steps]))
        if not cases:
            raise ValueError("save a workflow first; each one becomes a test")
        gateway = self.ws.gateway
        runs = [("Model on this computer", tuple(sorted(policy.LOCAL_PROVIDERS)))]
        cloud = tuple(n for n in gateway.system_two if n not in policy.LOCAL_PROVIDERS)
        if any(gateway.available().get(n) for n in cloud):
            runs.append(("Your accounts", cloud))
        lines = [
            evals.summary(
                label,
                evals.run(
                    gateway, cases, providers=providers, cancelled=self.stop.is_set, say=self.say
                ),
            )
            for label, providers in runs
            if not self.stop.is_set()
        ]
        if self.stop.is_set():
            lines.append("Stopped before the end.")
        if len(cases) > evals.MAX_CASES:
            lines.append(f"Only the first {evals.MAX_CASES} of {len(cases)} workflows were tested.")
        return "\n".join(lines)

    def _point(self, hwnds):
        from ghostcursor.harness.binding import bind
        from ghostcursor.harness.teach_live import (
            ABORTED,
            Observer,
            _escape_pressed,
            take_mark,
        )
        from ghostcursor.workspace.__main__ import reference_from

        observer = Observer(bind(hwnds))
        observer.start()
        try:
            mark = take_mark(
                observer,
                time.monotonic() + 120,
                escape=lambda: _escape_pressed() or self.stop.is_set(),
                enter=self.signalled,
                say=self.say,
            )
            frame = observer.latest()
            return (
                None
                if mark is ABORTED or frame is None
                else reference_from(mark, frame)
            )
        finally:
            observer.stop()

    def _teach(self, step, plan, hwnds, seconds, act=False, deny=()) -> str:
        from ghostcursor.harness.teach_live import run_model_teach

        outcome: list = []
        used: list = []
        checked: list = []
        apps = _app_names(hwnds)  # now, while the windows are the ones bound
        undoing = self._undo_plan is not None and self.ws.plan is self._undo_plan
        whole, tried = self.ws.plan, []  # another plan may be loaded meanwhile

        def before_act(number: int) -> None:
            tried.append(number)
            self._note_acting(step, number, plan, apps)

        def not_done(number: int) -> None:
            tried.remove(number)  # refused before any input: nothing to undo

        try:
            code = run_model_teach(
                "undo the changes Orbyn just made" if undoing else self.ws.goal,
                hwnds,
                seconds=seconds,
                plan=plan,
                outcome=outcome,
                say=self.say,
                confirm=self.signalled,
                stop=self.stop.is_set,
                act=act,
                deny=deny,
                rated=self._take_rating,
                used=used,
                skill=self._team_skill() if step == 1 else "",
                before_act=before_act,
                not_done=not_done,
                checked=checked,
            )
        except BaseException:
            self._can_resume(whole, step, outcome, act, tried)
            self._recover_run()  # the step it broke on may have happened
            raise
        self._can_resume(whole, step, outcome, act, tried)
        self._clear_acting()  # first: a run that ended is never "interrupted"
        self._offer_skill_repair(step, plan, used)
        self._remember_run(step, plan, apps, outcome, code, act, checked="".join(checked), tried=tried)
        # The reason itself can hold a control's name, which can be a document's:
        # shown now, on this screen; the saved chat goes to a model (rule 6).
        why = next((s[10:] for s in reversed(self.status) if s.startswith("[blocked] ")), "") if code == 2 else ""
        unseen = "nothing on the screen matched this step" if "no observed control fits" in why else ""
        line = self.ws.record_teach(step, outcome, code, "".join(checked), unseen)
        return f"{line} ({why})" if why else line

    # --- open, close and type, as said (D215) ---------------------------------

    def _commands(self, text: str, **how):
        from ghostcursor.workspace import commands

        try:
            return commands.parse(text, **how)
        except Exception:  # noqa: BLE001 - no app list: an ordinary message
            return None

    def _escaped(self) -> bool:
        from ghostcursor.harness.teach_live import _escape_pressed

        return _escape_pressed() or self.stop.is_set()

    def _command(self, text: str, guide: bool = False, **how) -> dict | None:
        """Do TEXT now if it is only direct commands, else None.
        TEXT is the person's own message and nothing else (rule 2)."""

        from ghostcursor.workspace import commands, projects

        if self.claude and not guide and _CLAUDE_HOW.fullmatch(text.strip()):
            self.ws._say("user", text)
            self.ws._say("assistant", reply := self._claude_now())
            self.speak(reply)
            return {"reply": reply, "did": "command", "planned": False}
        window = _CLAUDE_WINDOW.search(text)
        plain = text[: window.start()] + text[window.end() :] if window else text
        now = self.claude.project if self.claude else self.ws.current_project()
        claude = None if guide else projects.asked_claude(plain, now)
        if claude:
            self.ws._say("user", text)
            if claude[0] is None:
                reply = "Which project? Say, for example, \u201cwork on " + (next((p.name for p in projects.scan()), "") or "my project") + " with Claude Code\u201d."
                self.ws._say("assistant", reply)
            else:
                reply = self._open_claude(claude[0]) if window and not claude[1] else self._ask_claude(*claude)
            self.speak(reply)
            return {"reply": reply, "did": "command", "planned": False}
        found = self._commands(text, **how)
        try:
            asked = projects.asked_to_open(text) if projects.known() and not guide else None
        except OSError:
            asked = None
        if asked and (asked[1] or not found):  # "open Word" is the app, "open my Word project" is not
            self.ws._say("user", text)
            reply = self.run("Doing it", lambda: self._open_project(asked[0]))
            self.speak(reply.splitlines()[-1] if "\n" not in reply else reply)
            return {"reply": reply, "did": "command", "planned": False}
        if not found:
            return None
        self.ws._say("user", text)
        reply = commands.explain(found) if guide else self.run(
            "Doing it", lambda: commands.run(found, stop=self._escaped, say=self.say)
        )
        self.ws._say("assistant", reply)
        self.speak(reply)
        return {"reply": reply, "did": "command", "planned": False}

    def _open_project(self, project, editor: bool = True) -> str:
        """Open it, make it what this chat is about, and say where they left
        off: from Git and their own notes, without a model (D216)."""

        from ghostcursor.harness import act
        from ghostcursor.workspace import projects

        self.say(f"Opening {project.name}")
        self.ws.project = project.name
        where = act.open_project(project.path, editor=editor)
        reply = f"Opened {project.name} in {where}."
        if projects.is_private(project.name):  # the chat goes to a model
            reply += " Its notes stay private."
        else:
            reply += "\n" + projects.left_off(project)
        self.ws._say("assistant", reply)  # inside the job: "Keep private" waits for it
        return reply

    def _connect_project(self, folder: str) -> str:
        """Make the chosen folder a project and what this chat is about (D219)."""

        from ghostcursor.harness import act
        from ghostcursor.workspace import projects

        project = projects.connect(folder)
        if isinstance(project, int):
            reply = f"That folder holds projects: I now know the {project} in it. Say \u201cwork on\u201d and a name, or connect one of them so I can read its files too."
        else:
            self.ws.project = project.name
            reply = f"Connected {project.name}."
            if projects.is_private(project.name):  # the chat goes to a model
                reply += " It is kept private, so only its name is used in answers."
            else:
                reply += "\n" + projects.left_off(project) + "\nAsk me anything about it"
                reply += ", or say \u201cask Claude Code to\u2026\u201d and what to do in it." if act._claude() else "."
        self.ws._say("assistant", reply)
        return reply

    def _open_claude(self, project) -> str:
        """Claude Code in its own window, for the person to use (D217)."""

        from ghostcursor.harness import act
        from ghostcursor.workspace import claude_code

        try:
            if self.claude and self.claude.running:
                raise ValueError("Claude Code is still working here. Stop it first, or wait.")  # one talk, two hands
            act.open_claude(project.path, claude_code.session_of(project.path))
            self.ws.project = project.name
            reply = f"Claude Code is open in {project.name}, in its own window."
        except (ValueError, PermissionError) as exc:
            reply = str(exc)
        self.ws._say("assistant", reply)
        return reply

    def _ask_claude(self, project, task: str) -> str:
        """Give Claude Code the person's own words, here, where Orbyn sees
        each step, asks the person and judges the result (D218)."""

        from ghostcursor import audit
        from ghostcursor.workspace import claude_code

        run = self.claude
        try:
            if run and run.running and run.project != project.name:
                raise ValueError(f"Claude Code is still working in {run.project}. Stop it first, or wait.")
            ask = run.asking if run and run.project == project.name else None
            if ask and ask["kind"] == "question" and task:
                run.answer(ask["id"], "answer", text=task)
                reply = "Told Claude Code."
            else:
                if not run or run.project != project.name:
                    run = claude_code.Run(project.name, project.path, judge=self.ws.judge_work, asks=self._claude_asks, ended=self._claude_ended)
                before, self.claude = self.claude, run  # known first, so Stop and Keep private reach it
                try:
                    started = run.say(task)
                except BaseException:
                    if not run.running and self.claude is run:  # not when it was ended meanwhile
                        self.claude = before
                    raise
                self.ws.project = project.name
                if started:
                    audit.record("act_step", via="command", action="open", outcome="done")
                reply = (
                    f"Claude Code is working in {project.name}. It asks you here when it needs your permission, and Orbyn checks the result."
                    if started else "Claude Code gets that as soon as it has finished this part."
                )  # fmt: skip
        except (ValueError, PermissionError) as exc:
            reply = str(exc)
        except OSError:
            reply = "Windows could not start Claude Code."
        self.ws._say("assistant", reply)
        return reply

    def _end_claude(self) -> None:
        run, self.claude = self.claude, None
        if run is not None:
            run.close()

    def _claude_asks(self, run) -> None:
        self.say("Claude Code needs your answer")
        self.speak("Claude Code needs your answer.")

    def _claude_ended(self, run) -> None:
        from ghostcursor.workspace import projects

        if run is not self.claude or projects.is_private(run.project):  # the chat goes to a model
            return
        text = run.summary()
        self.ws._say("assistant", text)
        self.say("Claude Code has finished")
        self.speak(text.split("\n")[0])

    def _claude_now(self) -> str:
        from ghostcursor.workspace import projects

        run = self.claude
        if projects.is_private(run.project):  # the chat goes to a model
            return "That project is kept private."
        if run.asking:
            return f"Claude Code waits for you: {run.asking['title']}."
        if run.running:
            last = run.steps[-1]["text"] if run.steps else "it is starting"
            return f"Claude Code is still working in {run.project}. {len(run.steps)} steps so far. Last: {last[:200]}"
        return run.summary()

    def _claude_action(self, action: str, body: dict) -> dict:
        """The card's own buttons: each is a press of the person."""

        from ghostcursor.workspace import projects

        run = self.claude
        if run is None:
            raise ValueError("Claude Code is not working here.")
        text = str(body.get("text") or "").strip()
        if action == "claude_answer":
            answers = body.get("answers") if isinstance(body.get("answers"), dict) else None
            run.answer(str(body.get("id")), str(body.get("choice")), answers, text)
        elif action == "claude_stop":
            run.stop()
        elif action == "claude_close":
            self._end_claude()
        else:
            project = projects.find(run.project)
            if project is None:
                raise ValueError("That project was not found in your folders.")
            if action == "claude_window":
                return {"reply": self._open_claude(project)}
            if not text:
                raise ValueError("Say what Claude Code should do next.")
            self.ws._say("user", text)
            return {"reply": self._ask_claude(project, text)}
        return {}

    def _projects(self, action: str, body: dict) -> dict:
        from ghostcursor.harness import act
        from ghostcursor.workspace import projects

        name = body.get("name")
        if action == "projects_add":
            count = projects.add_folder(body.get("folder") if isinstance(body.get("folder"), str) else "")
            return {"count": count}
        if action == "project_connect":  # the person chose it in Windows' own window (D219)
            folder = body.get("folder") if isinstance(body.get("folder"), str) else ""
            return {"reply": self.run("Doing it", lambda: self._connect_project(folder))}
        if action == "projects_remove":
            projects.remove_folder(str(body.get("folder") or ""))
            if self.claude and projects.find(self.claude.project) is None:
                self._end_claude()
            return {}
        if action == "projects_list":
            return {
                "folders": [str(p) for p in (*projects.roots(), *projects.connected())],
                "suggested": "" if projects.known() else projects.suggested_folder(),
                "projects": [
                    {"name": p.name, "about": p.about or p.last, "kind": p.kind, "when": projects.ago(p.changed),
                     "private": projects.is_private(p.name)}
                    for p in projects.scan(fresh=body.get("fresh") is True)
                ],
            }  # fmt: skip
        if action == "project_leave":
            self.ws.project = ""
            return {}
        project = projects.find(name) if isinstance(name, str) else None
        if project is None:
            raise ValueError("That project was not found in your folders.")
        if action == "project_private":
            on = body.get("on") is True
            settings.set_private_project(project.name, on)
            working = projects.find(self.claude.project) if on and self.claude else None
            if on and self.claude and (working is None or act.private_part(working.path)):
                self._end_claude()  # it sends code to Anthropic
            # What this chat holds of it, or a reply or plan made from it (which
            # need not name it), would go with the next message: always start
            # a new one (rule 6).
            fresh = on and bool(self.ws.turns or self.ws.proposal)
            if fresh:
                self.ws.new_chat()
                self.ws.proposal = None
            if on:  # last: a file that cannot be written must not keep the rest from ending
                from ghostcursor.workspace import claude_code

                claude_code.forget_trust(project.path)  # and ask about it again
            return {"new_chat": True} if fresh else {}
        if action == "project_claude":  # a press; the words are the person's own
            task = " ".join(str(body.get("task") or "").split())
            return {"reply": self._ask_claude(project, task)}
        if action == "project_open":
            reply = self.run("Doing it", lambda: self._open_project(project, editor=body.get("folder") is not True))
            return {"reply": reply}
        raise ValueError("unknown action")

    def _to_open(self) -> str:
        """The app the goal names that has no window yet, or ""."""

        from ghostcursor.workspace import commands

        try:
            name = commands.named_in(self.ws.goal)
            return "" if not name or any(commands.is_window_of(w, name) for w in commands.windows()) else name
        except Exception:  # noqa: BLE001 - only a suggestion on the card
            return ""

    def _opened(self, name: str) -> int:
        from ghostcursor.workspace import commands

        self.say(f"Opening {name}")
        try:
            return commands.window_for(name, stop=self._escaped)
        except commands.Stopped:
            raise ValueError("Stopped.") from None

    def _can_resume(self, plan, start: int, outcome, act: bool, tried) -> None:
        """Where a run that ended early could go on. Only offered: the person
        picks the step, and approves the steps from there as for any run."""

        if not outcome and not tried:
            return  # nothing was done, so an earlier offer still holds
        after = start + len(outcome)
        # Steps done by hand under Guide me make an earlier offer out of date.
        self._resume = (plan, after) if act and plan is not None and after <= len(plan.steps) else None

    def _acting_path(self):
        return self.ws.root / f"{self.ws.topic}.acting.json"

    def _note_acting(self, start, number, plan, apps) -> None:
        """Written before Act does a step and removed when the run ends: if
        Orbyn dies in between, the next start knows which step may or may not
        have happened (NOCA, CommitJIT). Numbers and app names only. A failed
        write does not stop the work, as for the audit log."""

        from ghostcursor.workspace import write_atomic

        noted = (start, number)
        if getattr(self, "_noted", None) == noted and self._acting_path().exists():
            return  # the same step, waiting for a held key: once is enough
        row = {"at": round(self.clock()), "from_step": start, "step": start + number - 1,
               "total": len(plan.steps), "apps": sorted({a for a in apps if a})}  # fmt: skip
        try:
            self._acting_path().parent.mkdir(parents=True, exist_ok=True)
            write_atomic(self._acting_path(), json.dumps(row))
            self._noted = noted
        except OSError:
            pass

    def _recover_run(self) -> None:
        """An Act run that never ended: into the history, never repeated."""

        try:
            row = json.loads(self._acting_path().read_text(encoding="utf-8"))
            start, step, total = (int(row[k]) for k in ("from_step", "step", "total"))
            self._save_run({
                "at": round(float(row["at"])), "mode": "act", "from_step": start,
                "done": max(0, step - start), "total": total,
                "ended": f"interrupted at step {step}, which may or may not have happened: "
                "check it before you run this again",
                "apps": [str(a)[:80] for a in row["apps"]][:20],
            })  # fmt: skip
        except OSError:  # no such run, or it cannot be read or saved now: next start
            return
        except (ValueError, KeyError, TypeError, OverflowError):  # not a record of ours
            pass
        self._clear_acting()

    def _clear_acting(self) -> None:
        try:
            self._acting_path().unlink(missing_ok=True)
        except OSError:  # held by another program: emptied, it says nothing
            try:
                self._acting_path().write_text("", encoding="utf-8")
            except OSError:
                pass

    #: Runs kept in the Work tab's history (newest first).
    MAX_RUNS = 20

    def _runs_path(self):
        return self.ws.root / f"{self.ws.topic}.runs.json"

    def runs(self) -> list[dict]:
        try:
            rows = json.loads(self._runs_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [r for r in rows if isinstance(r, dict)][: self.MAX_RUNS] if isinstance(rows, list) else []

    def _save_run(self, row: dict) -> None:
        from ghostcursor.workspace import write_atomic

        self._runs_path().parent.mkdir(parents=True, exist_ok=True)
        write_atomic(self._runs_path(), json.dumps([row, *self.runs()][: self.MAX_RUNS], indent=1))

    def _remember_run(self, start, plan, apps, outcome, code, act, *, checked="", tried=()) -> None:
        """One line per Guide me / Do it for me run: when, which apps, steps
        done of how many, how it ended. No control names or screen text."""

        row = {
            "at": round(self.clock()),
            "mode": "act" if act else "guide",
            "from_step": start,
            "done": len(outcome),
            "total": len(plan.steps),
            "ended": {0: "finished", 2: "blocked", 3: "a window changed"}.get(code, "stopped"),
            "apps": sorted({a for a in apps if a}),
        }
        from ghostcursor.harness.teach import UNSEEN

        if code == 0 and len(outcome) < len(plan.steps):
            row["ended"] = "stopped"  # ESC, Stop or the time limit, not the end
        elif code == 0 and (unseen := sum(why == UNSEEN for _, why in outcome)):
            row["ended"] = f"finished, but {unseen} step(s) showed no change"
        if checked:
            row["ended"] += f"; {checked}"
        if max(tried, default=0) > len(outcome):  # Act began a step nobody saw finish
            row["tried"] = True
        self._save_run(row)
        stopped_at = len(outcome)  # PLAN is what was left from START on
        if code in (2, 3) and 0 <= stopped_at < len(plan.steps):  # D198: blocked or lost
            from ghostcursor.workspace import lessons

            for app in row["apps"] or [""]:
                lessons.record(app, plan.steps[stopped_at].instruction, row["ended"])

    def _team_skill(self) -> str:
        """The skill being replayed, if a verified team bundle installed it
        (its ratings go to the owner); "" for anything personal."""

        from ghostcursor.workspace import task_skills

        skill = getattr(self.ws, "active_skill", "")
        return skill if skill in task_skills.team_skill_names(dest_dir=self.skills_dir) else ""

    def _offer_skill_repair(self, start, plan, used) -> None:
        """A replayed skill whose recorded control now has another name (the
        app renamed or moved it, and Teach found it anyway): offer to update
        the skill. Nothing is saved without the person's OK."""

        skill = getattr(self.ws, "active_skill", "")
        if not skill or not used:
            return
        from ghostcursor.harness.watch import CONTENT_TYPES

        steps = list(self.ws.plan.steps) if self.ws.plan else []
        changes = []
        for number, name, kind in used:
            index = start - 1 + number - 1
            # A list item's or link's "new name" is content (a new mail subject),
            # not a rename: those are never written into a skill.
            if not 0 <= index < len(steps) or not name or kind in CONTENT_TYPES:
                continue
            match = _RECORDED.fullmatch(steps[index].instruction)
            name = " ".join(name.replace('"', "'").split())[:80]  # one quoted name, never more text
            if match and match.group("name") != name and match.group("kind") == kind:
                old = match.group("name")
                steps[index] = replace(
                    steps[index],
                    instruction=steps[index].instruction.replace(f'"{old}"', f'"{name}"', 1),
                )
                changes.append({"step": index + 1, "old": old, "new": name})
        if changes:
            from ghostcursor.providers import TeachPlan

            self.skill_repair = {"skill": skill, "changes": changes, "plan": TeachPlan(tuple(steps))}

    @staticmethod
    def natural_voice() -> bool:
        from ghostcursor import natural

        return natural.available()

    def speak(self, text) -> None:
        """Read a reply aloud when the person turned that on (on this PC,
        on its own thread: never holds the request)."""

        if not isinstance(text, str) or not text.strip() or not settings.read_aloud():
            return
        ear = self.listener
        if ear is not None and (ear.held is not None or ear.clock() < ear.armed_until):
            return  # the person is about to talk; the reply is on the screen
        if self._speaker is None:
            from ghostcursor.speech import Speaker

            self._speaker = Speaker()
        self._speaker.say(text[:1200])

    def today(self) -> dict:
        """The day at a glance: today's events and unread mail headers when
        those read-only views are connected, and research finished in the
        last day. Each part says why it is missing rather than failing."""

        from ghostcursor.workspace import connectors

        out: dict = {"events": [], "mail": [], "finished": [], "notes": []}
        if connectors.calendar_connected():
            try:
                out["events"] = connectors.agenda(days=1)
            except Exception as exc:  # noqa: BLE001 - shown on the card
                out["notes"].append(f"Calendar: {exc}")
        else:
            out["notes"].append("Calendar not connected (Settings › Setup › Connections).")
        if connectors.mail_connected():
            try:
                out["mail"] = connectors.unread(limit=5)
            except Exception as exc:  # noqa: BLE001 - shown on the card
                out["notes"].append(f"Mail: {exc}")
        else:
            out["notes"].append("Mail not connected (Settings › Setup › Connections).")
        day_ago = self.clock() - 24 * 3600
        with self._job_lock:
            jobs = list(self.background_jobs)
        out["finished"] = [
            {"question": j.get("question", ""), "id": j.get("id")}
            for j in jobs
            if j.get("state") == "finished" and (j.get("ended") or 0) >= day_ago
        ][-5:]
        return out

    def _from_video(self, note: str, record=None, transcribe=None) -> int:
        """Hear what this PC plays (a tutorial video), transcribe it here with
        Whisper, and plan from the transcript as from a written how-to. The
        audio never leaves the computer and is not kept; only the steps go to
        the model, as data."""

        from ghostcursor.harness.teach_live import _escape_pressed

        if record is None:
            from ghostcursor.loopback import record
        if transcribe is None:
            from ghostcursor.listen import transcribe
        aborted = []

        def stop():
            if _escape_pressed() or self.stop.is_set():
                aborted.append(True)
                return True
            return self.signalled()

        self.say("Play the tutorial now. Press Done when its steps are over; ESC stops.")
        samples = record(stop, max_seconds=900)
        if aborted:
            raise ValueError("Stopped; nothing was heard or kept.")
        self.say("Writing down what the video said (on this computer)...")
        # Whisper cannot be interrupted, so it runs aside: ESC and Stop end the
        # job at once and what it still writes is thrown away (rule 4).
        halted = threading.Event()

        def halt() -> bool:
            if _escape_pressed() or self.stop.is_set():
                halted.set()
            return halted.is_set()

        heard: dict = {}

        def write():
            try:
                heard["text"] = transcribe(samples)
            except BaseException as exc:
                heard["error"] = exc

        def finish(job):
            """Wait for JOB on this thread, reading ESC and Stop meanwhile."""

            job.start()
            while job.is_alive():
                if halt():
                    raise ValueError("Stopped; nothing was kept.")
                job.join(0.05)
            if halt():
                raise ValueError("Stopped; nothing was kept.")
            if "error" in heard:
                raise heard["error"]

        finish(threading.Thread(target=write, daemon=True, name="orbyn-transcribe"))
        transcript = heard["text"]
        if len(transcript.split()) < 8:
            raise ValueError("Too little speech was heard: play the video with sound, then try again")
        plan = self.ws.plan_from_guide(transcript, "the video you played", note, cancelled=halt)
        if plan is None and halt():  # a plan that came first stays, to read
            raise ValueError("Stopped; no plan was made.")
        if plan is None:
            raise ValueError("No plan: the model is not available.")
        return len(plan.steps)

    def _watch(self, hwnds, seconds) -> int:
        """Bind the chosen windows, watch the person's clicks until Done, ESC,
        Stop or the time limit, and make them the plan. Returns the steps."""

        from ghostcursor.harness.binding import bind
        from ghostcursor.harness.teach_live import Observer, _escape_pressed
        from ghostcursor.harness.watch import watch

        observer = Observer(bind(hwnds))
        observer.start()
        try:
            self.say("Watching: do the task in the chosen windows, then press Done. ESC stops.")
            plan = watch(
                observer,
                time.monotonic() + seconds,
                done=self.signalled,
                stop=lambda: _escape_pressed() or self.stop.is_set(),
                say=self.say,
            )
        finally:
            observer.stop()
        if plan is None:
            return 0
        self.ws._propose(plan)
        return len(plan.steps)

    def _take_rating(self):
        verdict, self._rating = self._rating, None
        return verdict

    def _voice(self):
        from ghostcursor.harness.teach_live import _escape_pressed
        from ghostcursor import speech
        from ghostcursor.listen import record_utterance
        from ghostcursor.voice import dictate_goal, transcribe

        # The button starts it; a pause, the button again or Done ends it. The
        # draft goes to the composer for the user to correct and send, so
        # ``ask`` keeps it as is.
        pressed, failed = [True], []
        speech.silence_all()  # a reply being read must not end up in the message
        time.sleep(0.15)

        def write_down(samples):
            try:
                return transcribe(samples)
            except Exception as exc:  # noqa: BLE001 - said below, not "heard nothing"
                failed.append(exc)
                return ""

        said = dictate_goal(
            time.monotonic() + 120,
            ask=lambda _prompt: "",
            enter=lambda: pressed.pop() if pressed else self.signalled(),
            escape=lambda: _escape_pressed() or self.stop.is_set(),
            record=record_utterance,
            transcribe=write_down,
        )
        if failed:
            raise ValueError(
                "Orbyn could not start its speech model. It is fetched once (about 145 MB): "
                "check the internet connection and try again."
            )
        return said

    def _brain(self, body) -> str:
        brain = self.ws.brain
        verb = str(body.get("verb", ""))
        mid = body.get("id")
        if isinstance(mid, bool):
            mid = None  # true is not memory #1
        if verb == "forget" and isinstance(mid, int):
            return "forgotten" if brain.forget(mid) else "no such memory"
        if verb == "correct" and isinstance(mid, int):
            fixed = brain.correct(mid, str(body.get("text", "")))
            if fixed is None:
                raise ValueError("Not changed: it looks private, or that memory is gone.")
            return f"corrected as #{fixed.mid}"
        if verb == "add":  # the person's own note, under the same promotion rule
            text = body.get("text")
            if not isinstance(text, str) or not text.strip():
                raise ValueError("write what Orbyn should know")
            if brain.paused:
                return "not kept: remembering is off"
            kept = brain.remember(
                "fact", text, origin="user_stated", confidence=1.0,
                user_turn=text, source="added in Memory",
            )
            return "kept" if kept else "not kept: it looks private, or is too long"
        if verb in ("pause", "resume"):
            brain.pause(verb == "pause")
            return f"learning {verb}d"
        if verb == "erase" and body.get("confirm") == "yes":
            brain.erase_all()
            return "erased"
        raise ValueError("unknown brain action")

    def close(self) -> None:
        self.stop.set()
        if self.claude is not None:
            self.claude.close()
        self.jobs.submit(self.ws.brain.close).result()
        self.jobs.shutdown()


def _default_workspace(topic: str):
    from ghostcursor.providers import Gateway
    from ghostcursor.workspace.brain import Brain
    from ghostcursor.workspace.knowledge import Knowledge
    from ghostcursor.workspace.session import Workspace

    return Workspace(topic, Gateway(), Brain(), knowledge=Knowledge())


#: A reply that means only "yes, do it" (D200). A fixed list, never the
#: model's guess, so a vague or qualified reply never starts a job.
_YES = frozenset(
    "yes|yeah|yep|yup|sure|ok|okay|go ahead|do it|go for it|please|please do|"
    "yes please|sure please|ok please|ok do it|yes do it|sounds good|haan|ji".split("|")
)


def _plain_yes(text: str) -> bool:
    words = "".join(c for c in text.lower() if c.isalpha() or c.isspace()).split()
    return " ".join(words) in _YES


def _whole(value) -> int:
    """A request's id or index as an int; anything else is a plain refusal,
    not a server error (a list, a float, a number SQLite cannot hold)."""

    if value is None or value == "":
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise ValueError("expected a whole number")
    number = int(value)  # a non-numeric string is a ValueError already
    if abs(number) >= 2**63:
        raise ValueError("expected a whole number")
    return number


#: What a reloaded or restored one-time link shows (it opens Orbyn only once).
USED_LINK = (
    b"<!doctype html><meta charset=utf-8><title>Orbyn</title>"
    b"<body style='font:16px Segoe UI,sans-serif;margin:40px;max-width:520px'>"
    b"<h2>This Orbyn link was already used</h2><p>For your privacy each link "
    b"opens Orbyn once. Open Orbyn again from its bar at the top of the "
    b"screen (Open) or from the Start menu.</p>"
)


def make_server(app: App, token: str, port: int = 0) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):  # the page's text never reaches a log
            pass

        def _allowed(self) -> bool:
            host_ok = self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
            return host_ok

        def _send(self, code: int, body: bytes, kind: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'unsafe-inline'; "
                "style-src 'unsafe-inline'; connect-src 'self'; img-src data:; "
                "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path, _, query = self.path.partition("?")
            given = query[2:] if query.startswith("t=") else ""
            code = query[2:] if query.startswith("c=") else ""
            if (
                path != "/"
                or not self._allowed()
                or not (
                    hmac.compare_digest(given.encode(), token.encode())
                    or (code and app.use_launch_code(code))
                )
            ):
                if code and path == "/" and self._allowed():  # reloaded or restored
                    return self._send(410, USED_LINK, "text/html; charset=utf-8")
                return self._send(404, b"", "text/plain")
            page = PAGE.read_text(encoding="utf-8").replace("__TOKEN__", token)
            self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")

        def do_POST(self):
            given = self.headers.get("X-Orbyn-Token", "")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            # Only the page itself may send a large file, and only to be read.
            allowed = hmac.compare_digest(given.encode(), token.encode())
            big = self.path == "/api/file_text"
            limit = MAX_FILE_BODY if allowed and big else MAX_BODY
            # Read the body even when refusing: closing with unread bytes
            # resets the connection instead of delivering the 403.
            raw = self.rfile.read(length) if 0 < length <= limit else b""
            if length > limit:  # drain a bounded amount, then close, so the
                self.close_connection = True  # page sees the 403, not a reset
                left = min(length, 16 * MAX_BODY)
                while left > 0:
                    chunk = self.rfile.read(min(65536, left))
                    if not chunk:
                        break
                    left -= len(chunk)
            if (
                not self.path.startswith("/api/")
                or not self._allowed()
                or not allowed
                or self.headers.get("Content-Type") != "application/json"
                or not 0 <= length <= limit
            ):
                return self._send(403, b"{}", "application/json")
            try:
                body = json.loads(raw or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("body must be an object")
                result, code = app.handle(self.path[5:], body), 200
            except (ValueError, PermissionError) as exc:
                result, code = {"error": str(exc)}, 400
            except Exception as exc:  # the page shows it; the app keeps running
                # Plain words first; the type and detail stay for diagnosis.
                result, code = {
                    "error": (
                        "Orbyn hit a problem it did not expect, and a note was kept on "
                        f"this PC. Try again. ({type(exc).__name__}: {exc})"
                    )[:300]
                }, 500
                try:  # and a local, scrubbed record, so it can be found later
                    from ghostcursor.workspace import crashlog

                    if _note_request_error():
                        crashlog.write_crash(exc)
                except Exception:
                    pass
            self._send(code, json.dumps(result).encode("utf-8"), "application/json")

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def _edge_app_windows() -> set[int]:
    import win32api
    import win32con
    import win32gui
    import win32process

    found = set()

    def collect(hwnd, _):
        if win32gui.GetWindowText(hwnd) != APP_TITLE:
            return
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        try:
            process = win32api.OpenProcess(
                win32con.PROCESS_QUERY_INFORMATION | win32con.PROCESS_VM_READ,
                False,
                pid,
            )
            try:
                if (
                    Path(win32process.GetModuleFileNameEx(process, 0)).resolve()
                    == EDGE.resolve()
                ):
                    found.add(hwnd)
            finally:
                process.Close()
        except OSError:
            pass

    win32gui.EnumWindows(collect, None)
    return found


def open_window(url: str, *, docked: bool = False) -> None:
    """Edge app window with native drag and resize; any browser otherwise."""

    if not EDGE.exists():
        import webbrowser

        # Another browser keeps the address in its history and session
        # restore: open it with a one-time code, never the page token.
        try:
            code = _post(url, "launch_code", {})["code"]
        except Exception:  # noqa: BLE001 - say so rather than leak the token
            _notice("Orbyn could not open its window; install Microsoft Edge or try again.")
            return
        webbrowser.open(url.split("?", 1)[0] + "?c=" + code)
        return
    import win32api
    import win32gui

    width, height = (460, 860) if docked else (640, 720)
    screen_w = win32api.GetSystemMetrics(0)
    screen_h = win32api.GetSystemMetrics(1)
    left = max(0, screen_w - width - 16) if docked else max(0, (screen_w - width) // 2)
    top = 24 if docked else max(0, (screen_h - height) // 4)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    before = _edge_app_windows()
    subprocess.Popen(
        [
            str(EDGE),
            "--new-window",
            f"--app={url}",
            f"--user-data-dir={Path(base) / 'GhostCursor' / 'app-profile'}",
            f"--window-size={width},{height}",
            f"--window-position={left},{top}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-features=Translate",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
        ]
    )
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        new = _edge_app_windows() - before
        if new:
            if len(new) == 1:
                win32gui.MoveWindow(new.pop(), left, top, width, height, True)
            break
        time.sleep(0.05)


#: A step Watch me recorded: Click "Name" (Type), or Click into "Name" (Type) and type.
_RECORDED = re.compile(r'Click (?:into )?"(?P<name>[^"]*)" \((?P<kind>\w+)\)(?: and type)?')


def _app_names(hwnds) -> list[str]:
    from ghostcursor.harness.binding import identify

    names = []
    for hwnd in hwnds:
        try:
            identity = identify(hwnd)
        except Exception:  # noqa: BLE001 - a window gone: name unknown
            identity = None
        names.append(identity.executable if identity else "")
    return names


def _team_role() -> str:
    try:
        from ghostcursor.workspace import team

        return team.role()
    except Exception:  # noqa: BLE001 - no team policy readable: solo
        return "solo"


def _skill_names(skills_dir) -> list[str]:
    from ghostcursor.workspace import task_skills

    try:
        return task_skills.list_skills(dest_dir=skills_dir)[:50]
    except OSError:
        return []


def _startup_link() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    return Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Orbyn.lnk"


def _packaged_exe() -> Path | None:
    """Orbyn.exe when running packaged; None from source (nothing to start)."""

    exe = Path(sys.executable)
    return exe if getattr(sys, "frozen", False) and exe.name.lower() == "orbyn.exe" else None


def autostart_on() -> bool:
    return _startup_link().exists()


def set_autostart(on: bool, *, exe: Path | None = None) -> None:
    """A shortcut in this user's Startup folder (no registry, no service):
    Orbyn opens as the island when the person signs in. Off removes it."""

    link = _startup_link()
    if not on:
        link.unlink(missing_ok=True)
        return
    exe = exe or _packaged_exe()
    if exe is None:
        raise ValueError("Start with Windows needs the installed Orbyn app")
    import pythoncom
    import win32com.client

    link.parent.mkdir(parents=True, exist_ok=True)
    pythoncom.CoInitialize()  # the page's requests run on threads without COM
    try:
        shortcut = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(link))
        shortcut.TargetPath = str(exe)
        shortcut.WorkingDirectory = str(exe.parent)
        shortcut.Description = "Orbyn"
        shortcut.Save()
        del shortcut  # released before COM ends
    finally:
        pythoncom.CoUninitialize()


def _lock_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "GhostCursor" / "app.lock"


def _post(url: str, action: str, body: dict, timeout: float = 10) -> dict:
    """One token-protected API call to the running instance at URL."""

    import urllib.parse
    import urllib.request

    parts = urllib.parse.urlparse(url)
    token = urllib.parse.parse_qs(parts.query).get("t", [""])[0]
    data = json.dumps(body, ensure_ascii=False).encode(
        "utf-8"
    )  # \uXXXX would pass MAX_BODY
    if len(data) > MAX_BODY:  # control characters still escape to six bytes each
        raise ValueError("that file is too large to send to Orbyn")
    request = urllib.request.Request(
        f"http://{parts.netloc}/api/{action}",
        data,
        {"Content-Type": "application/json", "X-Orbyn-Token": token},
    )
    # This computer's own app: never through a proxy from the environment
    # (the request carries the file and the page token).
    opened = (
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=timeout)
        if urllib.request.getproxies()
        else urllib.request.urlopen(request, timeout=timeout)
    )
    with opened as response:
        return json.load(response)


def _notice(text: str) -> None:
    """Tell the user why a shell-verb launch did nothing (no console there)."""

    try:
        import win32api

        win32api.MessageBox(0, text, "Orbyn", 0x40)
    except Exception:
        print(text)


def _live_instance_url() -> str | None:
    """The URL of an Orbyn already serving on this machine, or None.

    Single-instance guard: double-clicking the app while it is running must
    re-open its window, not silently start a second server behind a locked Edge
    profile (which showed nothing). The lock holds the running instance's URL;
    an instance is "live" only if Orbyn itself answers there with this token.
    An open port is not enough: after a crash or a restart Windows hands the
    old port to another program, and Orbyn would then open that program's page
    and never start.
    """
    try:
        url = _lock_path().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not url.startswith("http://127.0.0.1:"):
        return None
    try:
        port = int(url.split(":")[2].split("/")[0])
    except (ValueError, IndexError):
        return None
    import http.client

    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            pass
        state = _post(url, "state", {}, timeout=8)
    except (OSError, ValueError, http.client.HTTPException):
        return None
    return url if isinstance(state, dict) and "busy" in state else None


def _write_lock(url: str) -> None:
    try:
        p = _lock_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(url, encoding="utf-8")
    except OSError:
        pass  # a read-only FS just loses the single-instance guard; never fatal


def _clear_lock() -> None:
    try:
        _lock_path().unlink()
    except OSError:
        pass


#: "Search the web for ...": the person asked for the web in so many words.
_LOOK_UP = re.compile(
    r"(?:(?:hey bro|orbyn|please|can you|could you)[\s,]+)*(?:search|look)(?: on| in)?(?: the)? (?:web|internet|online)(?: for| about)?\s+(?P<q>.+)", re.I | re.S)  # fmt: skip


#: Asking how it goes is answered from its record, not by a model.
_CLAUDE_HOW = re.compile(
    r"(?:(?:hey bro|orbyn|please)[\s,]+)*(?:what(?:'s| is| did| has)|how(?:'s| is)|is) (?:claude|cloud)(?: ?code)?(?: (?:doing|going|do|done|up to|finished|ready|say))?(?: now| so far)?[ ?.!]*", re.I)  # fmt: skip
_CLAUDE_WINDOW = re.compile(r"\s+in (?:a|its own|a new|the) (?:window|terminal)\b", re.I)


def _claude_ready() -> bool:
    from ghostcursor.harness import act

    return act._claude() is not None


def _voice_ready() -> bool:
    """Are speech recognition and microphone capture part of this Orbyn?"""

    import importlib.util

    return all(importlib.util.find_spec(m) for m in ("faster_whisper", "sounddevice"))


def _find_ollama() -> str | None:
    """ollama.exe from an absolute PATH folder, never the current folder.

    Not shutil.which: on Windows it searches the current folder first even
    when given explicit folders (unless NoDefaultCurrentDirectoryInExePath is
    set), and "Ask Orbyn about this file" can start Orbyn in a folder someone
    else controls, where a planted ollama.exe would run."""

    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')  # PATH entries may be quoted
        # A drive or UNC prefix: "\tools" is absolute in ntpath yet means
        # "the current drive", which is not a fixed place either.
        if folder and os.path.isabs(folder) and os.path.splitdrive(folder)[0]:
            candidate = os.path.join(folder, "ollama.exe")
            if os.path.isfile(candidate):
                return candidate
    return None


def _ensure_ollama() -> None:
    """Best-effort: if the local model server is installed but not answering,
    start it so planning/Teach work on first launch instead of reporting
    'model unavailable'. Local only (127.0.0.1:11434); never fatal, never waits."""

    try:
        with socket.create_connection(("127.0.0.1", 11434), timeout=1):
            return  # already serving
    except OSError:
        pass

    # Absolute PATH entries only: shutil.which on Windows also searches the
    # current folder, and "Ask Orbyn about this file" can start Orbyn in a
    # folder someone else controls (a planted ollama.exe there would run).
    exe = _find_ollama()
    if not exe:
        return  # not installed; the UI already reports model-unavailable cleanly
    dll_dir = None
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        import ctypes

        dll_dir = ctypes.windll.kernel32.SetDllDirectoryW
        dll_dir(None)  # PyInstaller's bundled DLL path must not reach Ollama.
    try:
        subprocess.Popen(
            [exe, "serve"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            # The packaged app has no console, so Windows would open one here
            # and leave it on screen.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        pass
    finally:
        if dll_dir is not None:
            dll_dir(sys._MEIPASS)


def _shown_scope(scope: str) -> str:
    """The Brain's name for a file made to be shared; "my" for a private one."""

    return "my" if redact.scrub(scope.replace("-", " "), terms=settings.private_terms())[1] else scope


def _guides_all():
    from ghostcursor.workspace import guides

    try:
        return guides.all_guides()
    except OSError:
        return []


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    from ghostcursor import crashreport

    crashreport.install()  # sends nothing unless the person opted in (D191)
    if argv and argv[0] in ("--version", "-v"):
        from ghostcursor import __version__

        print(f"Orbyn {__version__}")
        return 0
    if argv and argv[0] in ("--help", "-h"):
        print(__doc__)
        return 0
    if argv and argv[0] == "--agent-server":  # read-only MCP over stdin/stdout
        from ghostcursor import agent_server

        return agent_server.main(argv[1:])
    offered = None
    if (
        len(argv) == 2 and argv[0] == "--ask-file"
    ):  # Explorer: Ask Orbyn about this file
        try:
            offered = read_text_file(argv[1])
        except ValueError as exc:
            _notice(str(exc))
            return 2
        argv = ["--window"]
    docked = bool(argv and argv[0] == "--dock")
    windowed = bool(argv and argv[0] in ("--dock", "--window"))
    if windowed:
        argv = argv[1:]
    if len(argv) > 1:  # at most one topic; no arg opens the default workspace
        print(__doc__)
        return 2
    existing = _live_instance_url()
    if existing is not None and offered is not None:
        try:
            _post(existing, "offer_file", {"name": offered[0], "material": offered[1]})
        except ValueError as exc:
            _notice(str(exc))
            return 2
        except OSError:
            _notice("Orbyn is running but did not accept the file; try again.")
            return 2
    if existing is not None:  # already running: re-open its window, don't double-start
        if not windowed:
            import win32gui
            from ghostcursor.workspace.island import CLASS, SHOW_MESSAGE

            island_hwnd = win32gui.FindWindow(CLASS, None)
            if island_hwnd:
                win32gui.PostMessage(island_hwnd, SHOW_MESSAGE, 0, 0)
                return 0  # reveal the existing island, including after Hide
        open_window(existing, docked=docked)
        return 0
    _ensure_ollama()  # start the local model if it is installed but not running
    app = App(argv[0] if argv else "workspace")
    app.offered_file = offered
    token = secrets.token_urlsafe(32)
    server = make_server(app, token)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/?t={token}"
    _write_lock(url)
    # Without the speech parts (the packaged app leaves them out) the
    # microphone stays shut: it could hear and never understand.
    wake, hotkey = settings.listening() if _voice_ready() else (False, None)
    island = None
    if windowed:
        open_window(url, docked=docked)
    if not windowed or wake:  # "Hey Bro" must go on working when the window is closed
        from ghostcursor.workspace.island import Island

        island = Island(app, url, open_window, voice_hotkey=hotkey)
        app.voice_to = island.voice
    from ghostcursor.workspace import commands

    # Read now, off the window: the first "open Word" must not wait for it.
    threading.Thread(target=commands.warm, daemon=True, name="orbyn-app-list").start()
    listener = None
    if wake or hotkey:
        from ghostcursor.listen import Listener, chime

        listener = Listener(app.heard, say=app.say, hotkey=hotkey, wake=wake, sound=chime)
        app.listener = listener
        listener.start()
        if island is not None:
            island.listener = listener
        app.say(
            'Say "Hey Bro" or press '
            + (hotkey or "the hotkey (off)").title()
            + " to talk to Orbyn."
        )
    try:
        # Enabled routines keep the process alive after the window closes.
        while not app.quit_requested.is_set() and (
            (island is not None and not island.closed)
            or app.busy
            or app.has_enabled_routines()
            or time.monotonic() - app.seen < QUIT_AFTER_S
        ):
            app.tick_routines()
            if island is not None and not island.closed:
                island.tick()
            if island is not None and not island.closed:
                island.idle(0.25)
            else:
                time.sleep(0.25 if island is not None else 1)
    except KeyboardInterrupt:
        pass
    finally:
        if island is not None and not island.closed:
            import win32gui

            win32gui.DestroyWindow(island.hwnd)
        if listener is not None:
            listener.stop()
        server.shutdown()
        app.close()
        _clear_lock()
    return 0


if __name__ == "__main__":
    sys.exit(main())


