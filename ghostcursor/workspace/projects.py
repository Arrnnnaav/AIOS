"""Your projects (D216): the folders inside the ones the person added, what
each is and where they left off, so "work on MarketHub" opens it and the chat
knows it.

Everything is read on this computer, when asked. Read are the notes at the top
of a project (README, CLAUDE, TODO...) and Git's own record of the last
commits, and no program is run. In a folder the person connected itself (D219)
also its code and documents that match the question; never a settings or key
file, a link, or what a tool put there. The chat may send the parts
that match the question to the person's model, scrubbed like any other text;
a project marked private never goes. Folder paths are never part of that.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path

from ghostcursor import redact, settings

MAX_PROJECTS = 200
MAX_NOTE_BYTES = 60_000
CONTEXT_CHARS = 4_000
FRESH_S = 60.0

#: The only files read, first come first shown.
NOTES = ("README.md", "README.txt", "README", "CLAUDE.md", "AGENTS.md", "TODO.md", "TASKS.md", "ROADMAP.md", "NOTES.md")
_NEXT = ("TODO.md", "TASKS.md", "ROADMAP.md")
_KINDS = (("package.json", "JavaScript"), ("pyproject.toml", "Python"), ("requirements.txt", "Python"),
          ("Cargo.toml", "Rust"), ("go.mod", "Go"), ("pom.xml", "Java"), ("build.gradle", "Java"))  # fmt: skip


@dataclass(frozen=True)
class Project:
    name: str
    path: Path
    about: str = ""
    kind: str = ""
    changed: float = 0.0  # the last commit, else the folder's own time
    last: str = ""  # the last commit's subject
    connected: bool = False  # chosen itself (D219): its files may be read too


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def _words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", text.casefold()))


_DONE = re.compile(r"^\S+ \S+ .*> (\d{1,11}) [+-]\d{4}\t(?:commit(?: \([a-z]+\))?|cherry-pick|merge [^:]*|rebase \([a-z]+\)): (.+)$")


def _commits(path: Path) -> list[tuple[float, str]]:
    """(when, subject) of the commits made here, newest first, from Git's own
    plain record of them. Git itself is never run: a downloaded repository's
    settings can make it start a program (review of D216)."""

    git = path / ".git"
    log = git / "logs" / "HEAD"
    try:
        linked = any(p.is_symlink() or p.is_junction() for p in (git, log.parent, log))
        if linked or not log.is_file():  # a link could lead to another computer
            return []
        with log.open("rb") as file:
            file.seek(max(0, log.stat().st_size - MAX_NOTE_BYTES))
            lines = file.read(MAX_NOTE_BYTES).decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    found: list[tuple[float, str]] = []
    for line in reversed(lines):
        if (m := _DONE.match(line)) and not m[2].startswith("returning to ") and m[2] not in [s for _, s in found]:  # an amended one once
            found.append((float(m[1]), m[2][:160]))
        if len(found) == 4:
            break
    return found


def _read(path: Path) -> str:
    try:
        if path.is_symlink() or not path.is_file():
            return ""
        with path.open("rb") as file:
            return file.read(MAX_NOTE_BYTES).decode("utf-8", "replace")
    except OSError:
        return ""


def _about(text: str) -> str:
    """The first plain sentence or two of a README."""

    for part in re.split(r"\n\s*\n", re.sub(r"<[^>]*>|<!--.*?-->|```.*?```", " ", text, flags=re.S)):
        line = " ".join(l.strip() for l in part.splitlines() if not re.match(r"\s*(#|!\[|\[!|[|>=-]{2,}|\* |- )", l))
        line = " ".join(re.sub(r"!?\[([^\]]*)\]\([^)]*\)|[*_`]", r"\1", line).split())
        if line.endswith(":") and ". " in line:  # it leads into a list: keep the sentences before
            line = line[: line.rindex(". ") + 1]
        if len(line) >= 25:
            return line if len(line) <= 220 else line[:220].rsplit(" ", 1)[0] + "\u2026"
    return ""


def _look(path: Path) -> Project:
    about = next((a for n in NOTES[:5] if (a := _about(_read(path / n)))), "")
    kind = next((k for f, k in _KINDS if not (path / f).is_symlink() and (path / f).is_file()), "")
    changed, last = next(iter(_commits(path)), (path.stat().st_mtime, ""))
    return Project(path.name, path, about, kind, changed, last)


_lock = threading.Lock()
_seen: dict = {"at": 0.0, "roots": None, "found": ()}


def roots() -> tuple[Path, ...]:
    return tuple(Path(p) for p in settings.project_folders())


def connected() -> tuple[Path, ...]:
    return tuple(Path(p) for p in settings.connected_projects())


def known() -> bool:
    """Whether the person added or connected anything at all."""

    return bool(roots() or connected())


def scan(*, fresh: bool = False) -> tuple[Project, ...]:
    """Every project, the one worked on last first. Kept for a minute."""

    folders, single = roots(), connected()
    with _lock:
        if not fresh and _seen["roots"] == (folders, single) and time.monotonic() - _seen["at"] < FRESH_S:
            return _seen["found"]
        paths = [p for p in single if p.is_dir() and p.resolve() == p]  # not a link put there since
        for folder in folders:
            try:
                paths += [p for p in folder.iterdir()
                          if not p.is_symlink() and not p.is_junction() and p.is_dir() and p.name[0] not in ".$_" and p.resolve() not in single]  # fmt: skip
            except OSError:
                continue  # an unplugged drive: its projects are just not there
        from concurrent.futures import ThreadPoolExecutor

        def look(path):
            try:
                return replace(_look(path), connected=path in single)
            except OSError:
                return None

        with ThreadPoolExecutor(8) as pool:
            found = [p for p in pool.map(look, paths[:MAX_PROJECTS]) if p]
        found = tuple(sorted(found, key=lambda p: -p.changed))
        _seen.update(at=time.monotonic(), roots=(folders, single), found=found)
        return found


def _checked(folder: str) -> Path:
    path = Path(str(folder).strip().strip('"'))
    if not path.is_absolute() or str(path).startswith("\\\\") or not path.is_dir():
        raise ValueError("That folder was not found. Paste its full path, like D:\\Projects.")
    whole = (Path.home().resolve(), Path(os.environ.get("SystemRoot", "C:\\Windows")).resolve())
    if path == Path(path.anchor) or any(w.is_relative_to(path.resolve()) for w in whole):  # C:\\Users too
        raise ValueError("Choose the folder of your project or projects, not a whole drive or your home folder.")
    return path


def add_folder(folder: str) -> int:
    """Add a folder that holds projects; returns how many it has now."""

    path = _checked(folder)
    kept = [str(p) for p in roots()]
    if path.resolve() not in [Path(p).resolve() for p in kept]:
        settings.set_project_folders([*kept, str(path)])
    return len(scan(fresh=True))


def connect(folder: str) -> Project | int:
    """Connect the one folder the person chose (D219), wherever it is: the
    project it now is, or, when it only holds projects, how many it has."""

    path = _checked(folder).resolve()
    if str(path).startswith("\\\\"):  # a drive letter or link that leads to another computer
        raise ValueError("Choose a folder on this computer.")
    kept = [p for p in connected() if p.is_dir()]
    if path not in kept:
        if path in [p.resolve() for p in roots()] or _holds_projects(path):
            add_folder(str(path))
            return sum(p.path.resolve().parent == path for p in scan())
        if any(p.name.casefold() == path.name.casefold() and p.path.resolve() != path for p in scan(fresh=True)):
            raise ValueError(f"You already have a project called {path.name}. Rename one of the two folders, then connect it.")
        settings.set_connected_projects([*map(str, connected()), str(path)])
    return next(p for p in scan(fresh=True) if p.path == path)


def _is_project(path: Path) -> bool:
    return any((path / n).exists() for n in (".git", *NOTES, *(f for f, _ in _KINDS)))


def _holds_projects(path: Path) -> bool:
    if _is_project(path):
        return False
    with os.scandir(path) as inside:
        return sum(e.is_dir(follow_symlinks=False) and _is_project(Path(e.path)) for e in list(inside)[:MAX_PROJECTS]) > 1


def remove_folder(folder: str) -> None:
    settings.set_project_folders([str(p) for p in roots() if str(p) != folder])
    settings.set_connected_projects([str(p) for p in connected() if str(p) != folder])
    scan(fresh=True)


def suggested_folder() -> str:
    """A likely projects folder on this PC, offered and never added by itself."""

    names = ("PROJECTS", "Projects", "source\\repos", "dev", "code", "repos")
    places = [Path(f"{d}:\\") for d in "DEC"] + [Path.home(), Path.home() / "Documents"]
    return next((str(p / n) for p in places for n in names if (p / n).is_dir()), "")


# --- which project is meant ---------------------------------------------------


def find(said: str, among=None) -> Project | None:
    """The project SAID names: exactly, else as speech writes it ("market
    hub"). Two that sound alike: the one spelled so, else the one that says
    what it is, else the latest."""

    among = scan() if among is None else among
    exact = [p for p in among if p.name.casefold() == said.strip().casefold()]
    want = _norm(said)
    near = sorted((p for p in among if want and _norm(p.name) == want), key=lambda p: not p.about)
    return next(iter(exact or near), None)


_ASK = re.compile(
    r"^(?:(?:hey|ok|okay)\s+(?:bro|orbyn)[\s,]+)?(?:please\s+|can you\s+|could you\s+|let'?s\s+|i want to\s+)*"
    r"(?P<verb>open|work on|start on|continue|resume|go back to|get back to|show)\s+(?:with\s+|on\s+|working on\s+)?(?:my\s+|the\s+)?"
    r"(?P<name>.+?)(?P<said>\s+(?:project|repo|repository|folder|codebase|code))?(?:\s+please)?[\s.!?]*$",
    re.I,
)


def asked_to_open(message: str, among=None) -> tuple[Project, bool] | None:
    """(the project, did they say it is one) when MESSAGE only asks to open
    or continue one. A fixed form, never a model's reading of it."""

    found = _ASK.match(message.strip()) if len(message) <= 200 and "\n" not in message.strip() else None
    if not found:
        return None
    project = find(found["name"], among) or (found["said"] and find(found["name"] + found["said"], among)) or None
    return (project, bool(found["said"]) or found["verb"].lower() not in ("open", "show")) if project else None


#: "Claude Code", and what speech recognition makes of it (heard so far: cloud
#: code, clock code, cloudcode, chlorit code).
_CLAUDE = r"(?:claude(?:[ -]?code)?|(?:ch?l(?!ean|ear|ever|ient|ass|oj)[a-z]{1,6}|quad) ?code)"
_LEAD = re.compile(
    r"^(?:(?:hey|ok|okay)\s+(?:bro|orbyn)[\s,]+)?(?:(?:please|now|can you|could you|let'?s|i want (?:you )?to)[\s,]+)*", re.I)  # fmt: skip
_QUESTION = re.compile(r"^(?:how|what|why|who|when|where|which|is|are|do|does|did|should|can|could)\b|\?\s*$", re.I)
_WITH = re.compile(
    rf"^(?:open|work on|start on|start|continue|resume)\s+(?P<name>.+?)\s+(?:with|in|using)\s+{_CLAUDE}"
    r"(?:\s*[,:.]?\s*(?:(?:and|to|then)\s+)*(?P<task>.+))?$", re.I)  # fmt: skip
_TELL = re.compile(rf"^(?:ask|tell|get|use|let|have|open|start|run)\s+{_CLAUDE}(?:\s*[,:]?\s*(?:(?:to|and|then)\s+)*(?P<task>.+))?$", re.I)
_BY = re.compile(rf"^(?P<task>.+?)\s+(?:with|using)\s+{_CLAUDE}$", re.I)
_WHERE = re.compile(r"^(?P<task>.*?)\s*\b(?:in|on|for)\s+(?:my\s+|the\s+)?(?P<name>[^,:]+?)(?:\s+(?:project|repo|repository))?$", re.I)


def asked_claude(message: str, current: str | None = None, among=None) -> tuple[Project | None, str] | None:
    """(project, request) when MESSAGE asks for Claude Code to work on one;
    the project is None when it cannot be told which. CURRENT is the one the
    chat is about. None: not such a message."""

    text = _LEAD.sub("", message.strip()).rstrip(" .!")
    if len(text) > 2000 or "\n" in text or _QUESTION.search(text):
        return None
    if (found := _WITH.match(text)) and (project := find(re.sub(r"^(?:my|the)\s+|\s+(?:project|repo|repository)$", "", found["name"], flags=re.I), among)):
        return project, (found["task"] or "").strip()
    told = _TELL.match(text)
    found = told or _BY.match(text)
    if not found or (told and re.match(r"(?:open|start|run)\s", text, re.I) and not re.match(r"\w+\s+\w+[ -]?code\b", text, re.I)):
        return None  # "open Claude" is the desktop app
    task = (found["task"] or "").strip()
    where = _WHERE.match(task)
    if where and (project := find(where["name"], among)):
        rest = where["task"].strip()
        return project, "" if rest.lower() in ("", "work", "work on", "continue", "start") else rest
    if not told:
        return None  # "write a poem with claude": not about a project
    return find(current, among) if current else None, task


def named_in(message: str, among=None) -> Project | None:
    """The project MESSAGE is about. A name that is an ordinary word
    ("tracker", "location") counts only when they say it is a project."""

    text = f" {_words(message)} "
    best = None
    for project in scan() if among is None else among:
        name, joined = _words(project.name), _norm(project.name)
        if not joined:
            continue
        forms = {name, joined, _words(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", project.name))}
        plain = project.name.isalpha() and project.name[1:].islower() or len(joined) < 4 or project.name.islower() and project.name.isalpha()
        for form in forms:
            f = re.escape(form)
            said = rf" (?:project|repo|repository|app|codebase|folder) {f} | {f} (?:project|repo|repository|app|codebase|folder) | (?:working|work|worked) on (?:my |the )?{f} "
            if re.search(said if plain else f" {f} ", text):
                if best is None or len(joined) > len(_norm(best.name)):
                    best = project
    if best is None:
        return None
    alike = [p for p in (scan() if among is None else among) if _norm(p.name) == _norm(best.name)]
    spelled = [p for p in alike if p.name.casefold() in message.casefold()]
    return find(spelled[0].name, spelled) if spelled else find(best.name.replace("-", " "), alike) or best


_ALL = re.compile(r"\b(?:my|all|which|what|every|other)\s+(?:\w+\s+){0,2}projects\b|\bwhat (?:was|am|were|have) i (?:been )?(?:working|doing|building)|\bwhere did i leave off\b|\bwhat did i (?:do|build|work)", re.I)


def about_all(message: str) -> bool:
    return bool(_ALL.search(message))


# --- what is known about one --------------------------------------------------


def ago(when: float, now: float | None = None) -> str:
    days = int(((time.time() if now is None else now) - when) // 86400)
    return "today" if days < 1 else "yesterday" if days == 1 else f"{days} days ago" if days < 60 else f"{days // 30} months ago"


def _next_steps(path: Path, limit: int = 5) -> list[str]:
    for name in _NEXT:
        found = re.findall(r"^\s*(?:[-*]|\d+\.)\s*\[ \]\s*(.+)$", _read(path / name), re.M)
        if found:
            return [" ".join(re.sub(r"[*_`]", "", f).split())[:160] for f in found[:limit]]
    return []


def left_off(project: Project) -> str:
    """Where they left off, said by Git and their own notes; no model."""

    lines = [f"{project.name}: {project.about}" if project.about else f"{project.name}."]
    commits = [subject for _, subject in _commits(project.path)]
    if commits:
        lines.append(f"Last worked on {ago(project.changed)}:")
        lines += [f"- {c[:140]}" for c in commits]
    steps = _next_steps(project.path)
    if steps:
        lines.append("Next on your own list:")
        lines += [f"- {s}" for s in steps]
    return "\n".join(lines)


def is_private(name: str) -> bool:
    """Marked so, or inside a project that is."""

    if name in settings.private_projects():
        return True
    folders = settings.private_folders()
    project = find(name) if folders else None
    return bool(project) and any(project.path.resolve().is_relative_to(p) for p in folders)


#: Read in a connected folder. Settings and data (json, yaml, ini, csv, sql)
#: are where keys and other people's details are kept: never.
_CODE = frozenset(".py .js .jsx .ts .tsx .mjs .vue .svelte .html .css .scss .java .kt .go .rs .c .h .cpp .hpp .cs .rb .php .swift .dart .r .sh .ps1 .md .rst .tex".split())  # fmt: skip
_BUILT = frozenset("node_modules venv dist build out target vendor __pycache__ site-packages coverage".split())
#: Nor a file or folder of such a name (wp-config.php, settings.py, apiKeys.ts).
_SECRET = re.compile(
    r"settings|config|secret|credential|passw|(?:^|[\W_])(?:env|environments?|creds?|pass|pwd|private|tokens?|(?:api)?keys?)(?:[\W_]|$)", re.I)  # fmt: skip
#: A line that may give a password: what it quotes, and the next line's, is hidden.
_GIVES = re.compile(redact._SECRET_NAME + r"|pass\b|\bpw\b|creds?\b|auth(?!or)|log[_ ]?in|connect|identified\s+by|salt|sqli|pdo\b|mysql|://[^\s@]{0,200}@|\s-u\s?\S+:", re.I)
MAX_FILES, MAX_FILE_BYTES, SEARCH_S = 3000, 200_000, 1.5
MAX_LINE = 1000  # longer is made by a tool, and slow to look through
_ONLINE = 0x1000 | 0x40000 | 0x400000  # kept in the cloud: opening it would download it


def _files(path: Path, until: float):
    """(name inside the project, file) of what may be read, top folders first,
    until then. A folder with a private project's name is passed over."""

    private = {n.casefold() for n in settings.private_projects()}
    folders, seen = [(path, "")], 0
    for folder, inside in folders:  # grows while it is walked
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.casefold())
        except OSError:
            continue
        for e in entries:
            if time.monotonic() > until or seen >= MAX_FILES:
                return
            name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", e.name)
            if e.name[0] in ".$" or _SECRET.search(name) or e.is_symlink() or e.is_junction():
                continue
            if e.is_dir(follow_symlinks=False):
                if e.name.casefold() not in _BUILT | private:
                    folders.append((Path(e.path), f"{inside}{e.name}/"))
            elif os.path.splitext(e.name)[1].lower() in _CODE:
                seen += 1
                yield inside + e.name, e


def _masked(text: str) -> str:
    """Source code without what may be a password in it: the scrubber knows
    ``name = "value"``, code has many more ways to say it. Hides too much
    rather than too little."""

    text = "\n".join(line for line in text.splitlines() if len(line) <= MAX_LINE)
    lines, after = [], False
    for line in redact.scrub(text, redact.SECRETS)[0].splitlines():
        gives = bool(_GIVES.search(line))
        if gives or after:
            line = re.sub(r"[\"'`].*", "[hidden]", line)
            line = re.sub(r"\S{6,}", lambda m: "[hidden]" if re.search(r"[\d!$%^&*~?#@]", m[0]) and re.search(r"[^\W\d_]", m[0]) else m[0], line)
        lines.append(line)
        after = gives
    return "\n".join(lines)


def _in_files(path: Path, question: str, limit: int) -> str:
    """The files of a connected folder in one line, then the parts of up to
    four that share the most words with QUESTION. Nothing is kept."""

    from ghostcursor.workspace.session import _STOP, relevant

    words = set(re.findall(r"[^\W_]{3,}", question.casefold())) - _STOP
    names, best = [], []
    for name, entry in _files(path, time.monotonic() + SEARCH_S):
        names.append(name)
        if not words or name in NOTES:
            continue
        try:
            about = entry.stat(follow_symlinks=False)
            if about.st_size > MAX_FILE_BYTES or about.st_file_attributes & _ONLINE:
                continue
            with open(entry.path, "rb") as file:
                text = file.read(MAX_FILE_BYTES).decode("utf-8", "replace")
        except OSError:
            continue
        low, called = text.casefold(), name.casefold()
        if hits := sum((w in low) + 2 * (w in called) for w in words):
            best = sorted([*best, (hits, name, text)], key=lambda b: -b[0])[:4]
    if not names:
        return ""
    parts = [f"Files ({len(names)}): " + ", ".join(names)[: limit // 6]]
    parts += [f"From {name}:\n" + relevant(_masked(text), question, limit // 5) for _, name, text in best]
    return "\n\n".join(parts)


def context(project: Project, question: str, limit: int = CONTEXT_CHARS) -> str:
    """What a model may be given about it: where they left off, then the parts
    of its notes that match QUESTION. Nothing but the name when private."""

    from ghostcursor.workspace.session import relevant

    if is_private(project.name):
        return f"{project.name}: the person keeps this project's details private; say so if they are needed."
    start = left_off(project)[: limit // 2]
    notes = "\n\n".join(t for n in NOTES if (t := _read(project.path / n)))
    known = (start + "\n\n" + relevant(notes, question, limit - len(start))).strip()
    return known + "\n\n" + _in_files(project.path, question, limit) if project.connected else known


def overview(limit: int = 25) -> str:
    """The person's projects in one line each, private ones left out."""

    return "\n".join(
        f"{p.name} ({ago(p.changed)}): {(p.about or p.last or p.kind)[:140]}"
        for p in [p for p in scan() if not is_private(p.name)][:limit]
    )
