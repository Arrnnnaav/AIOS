"""Imported how-to guides: standard SKILL.md files (Claude Code, Codex and
OpenCode share the format: a front matter with ``name`` and ``description``,
then Markdown) kept on this computer and offered to the model as background
when a goal matches them.

A guide is know-how, never authority. It reaches a model only as tainted,
scrubbed text (so "ignore your rules" in a guide is data), and it starts
nothing: no script in it is run, no file it names is read, and Act still
needs the person's approval of every plan. Only the SKILL.md text is kept.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from ghostcursor.workspace import write_atomic

#: A guide bigger than this is refused: a skill is a page of advice.
MAX_GUIDE_BYTES = 32_000
#: At most this many guides ride along with one request.
MAX_RELEVANT = 2

_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?", re.S)
_WORD = re.compile(r"[a-z0-9]{4,}")
_COMMON = frozenset(
    "this that with from your what when have will into them they then than "
    "also make made more most such each only some like used uses using about "
    "skill skills file files user users".split()
)


def _dir(dest_dir: Path | None = None) -> Path:
    if dest_dir is not None:
        return dest_dir
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "GhostCursor" / "guides"


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:60]
    if not slug:
        raise ValueError("a guide needs a name with letters or digits")
    return slug


def parse(text: str) -> tuple[str, str, str]:
    """(name, description, body) of a SKILL.md. Refuses one without a name."""

    match = _FRONT.match(text)
    fields = {}
    if match:
        for line in match.group(1).splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip() in ("name", "description"):
                fields[key.strip()] = value.strip().strip("\"'")
    name = fields.get("name", "")
    if not name:
        raise ValueError("this is not a skill file: it has no name in its front matter")
    body = text[match.end():] if match else text
    return name, fields.get("description", ""), body.strip()


def import_guide(source: Path, *, dest_dir: Path | None = None) -> str:
    """Copy one SKILL.md (or a folder holding one) in; returns its name."""

    source = Path(source)
    if source.is_dir():
        source = source / "SKILL.md"
    if source.suffix.lower() != ".md":
        raise ValueError("choose a SKILL.md file")
    raw = source.read_bytes()
    if len(raw) > MAX_GUIDE_BYTES:
        raise ValueError(f"that guide is over {MAX_GUIDE_BYTES // 1000} KB; Orbyn keeps short ones")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("that file is not text") from exc
    return import_text(text, dest_dir=dest_dir)


def import_text(text: str, *, dest_dir: Path | None = None) -> str:
    """Keep one SKILL.md given as text; returns its name."""

    if not isinstance(text, str) or len(text.encode("utf-8")) > MAX_GUIDE_BYTES:
        raise ValueError(f"that guide is over {MAX_GUIDE_BYTES // 1000} KB; Orbyn keeps short ones")
    name, _, _ = parse(text)
    folder = _dir(dest_dir)
    folder.mkdir(parents=True, exist_ok=True)
    write_atomic(folder / f"{_slug(name)}.md", text)
    return name


def all_guides(*, dest_dir: Path | None = None) -> list[tuple[str, str, str]]:
    """Every kept guide as (name, description, body), by name."""

    folder = _dir(dest_dir)
    out = []
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else ():
        try:
            out.append(parse(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, UnicodeDecodeError):
            continue  # a damaged guide is skipped, never fatal
    return out


def delete_guide(name: str, *, dest_dir: Path | None = None) -> bool:
    path = _dir(dest_dir) / f"{_slug(name)}.md"
    if not path.exists():
        return False
    path.unlink()
    return True


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.casefold()) if w not in _COMMON}


def relevant(query: str, *, dest_dir: Path | None = None) -> list[tuple[str, str]]:
    """(name, body) of up to MAX_RELEVANT guides whose name or description
    shares at least two words with ``query`` (or whose name is in it)."""

    asked = _words(query or "")
    low = (query or "").casefold()
    scored = []
    for name, description, body in all_guides(dest_dir=dest_dir):
        shared = len(asked & _words(f"{name} {description}"))
        if shared >= 2 or (len(name) >= 4 and name.casefold().replace("-", " ") in low):
            scored.append((shared, name, body))
    scored.sort(key=lambda s: -s[0])
    return [(name, body) for _, name, body in scored[:MAX_RELEVANT]]
