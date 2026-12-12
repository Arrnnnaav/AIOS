"""What Guide me and Do it for me learnt the hard way, per app (D198).

When a run stops before its plan is done, the step it stopped at and the app
are kept on this computer. The next plan sees the latest few as background
("last time, in powerpnt.exe, 'Click Fade' could not be done"), so the model
can choose another way. Like a run row, a lesson holds no screen text the
model did not already write into the plan; it reaches a model only as
tainted, scrubbed text, and it starts nothing.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from ghostcursor.redact import scrub

#: Lessons kept (oldest dropped) and offered to one plan.
MAX_KEPT = 200
MAX_OFFERED = 5
_LOCK = threading.Lock()


def _path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(base) / "GhostCursor" / "run-lessons.jsonl"


def record(app: str, step: str, ended: str, *, path: Path | None = None) -> None:
    line = {
        "at": round(time.time()),
        "app": str(app or "").lower()[:80],
        "step": " ".join(scrub(str(step or ""))[0].split())[:200],  # stored scrubbed
        "ended": str(ended)[:40],
    }
    if not line["step"]:
        return
    target = path or _path()
    with _LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        rows = recent(limit=MAX_KEPT, path=target)[::-1][-(MAX_KEPT - 1):]
        from ghostcursor.workspace import write_atomic

        write_atomic(target, "".join(json.dumps(r) + "\n" for r in [*rows, line]))


def recent(*, limit: int = MAX_OFFERED, path: Path | None = None) -> list[dict]:
    """The newest lessons first, one per (app, step)."""

    target = path or _path()
    try:
        raw = target.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out, seen = [], set()
    for text in reversed(raw):
        try:
            row = json.loads(text)
        except ValueError:
            continue  # a torn line is skipped, not fatal
        if not isinstance(row, dict) or not isinstance(row.get("step"), str):
            continue
        key = (row.get("app"), row["step"].casefold())
        if key in seen:
            continue
        seen.add(key)
        out.append(row)
        if len(out) >= limit:
            break
    return out


def as_text(row: dict) -> str:
    return f"In {row.get('app') or 'an app'}, a run {row.get('ended')} at the step: {row['step']}"
