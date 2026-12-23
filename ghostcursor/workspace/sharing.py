"""Work on one case with teammates, through a folder they all can open (D194):
the team folder, or any OneDrive, SharePoint or network folder.

The folder holds one encrypted file per shared case. Only someone with the
case's code can read or change it; whoever runs the folder cannot. Each
person keeps their own sealed copy, so nothing is lost when the folder is out
of reach, and copies are merged: the newest of each field, every paper, each
check, and each person's answers with their name.

What a teammate's copy holds is someone else's data: it is checked for shape
and size before it is kept, shown as text, and reaches a model only as
tainted text, like any paper. Nothing in it can start anything.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import math
import re
import secrets
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ghostcursor import policy, settings
from ghostcursor.workspace import casecheck

SUFFIX = ".orbyn-case"
MAX_FILE, MAX_LOOK = 12 * 1024 * 1024, 200
FIELDS = ("title", "due", "renew", "rules", "facts", "closed")
VERDICTS = ("met", "not_met", "missing", "unclear")


class Stopped(ValueError):
    """Someone stopped sharing this case."""


def allowed() -> None:
    if not settings.teamwork():
        raise ValueError("working with teammates is switched off (Settings, Setup)")
    if policy.max_egress() < policy.TEXT:
        raise ValueError(policy.why_offline("sharing cases"))


# --- the code and the file ----------------------------------------------------


def new_code() -> str:
    """128 random bits, as groups a person can read out."""

    raw = base64.b32encode(secrets.token_bytes(16)).decode("ascii").rstrip("=")
    return "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def _key(code: str, cid: str) -> bytes:
    plain = re.sub(r"[^A-Z2-7]", "", str(code).upper())
    try:
        raw = base64.b32decode(plain + "=" * (-len(plain) % 8))
    except (binascii.Error, ValueError):
        raw = b""
    if len(raw) != 16:
        raise ValueError("that is not a sharing code")
    info = b"orbyn-case-v1|" + cid.encode("ascii")
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=info).derive(raw)


def lock(case: dict, code: str) -> bytes:
    nonce = secrets.token_bytes(12)
    cid = case["id"]
    sealed = AESGCM(_key(code, cid)).encrypt(
        nonce, json.dumps(outgoing(case)).encode("utf-8"), cid.encode("ascii")
    )
    return b"ORBYNCASE1" + nonce + sealed


def unlock(data: bytes, code: str, cid: str, now: float) -> dict:
    if len(data) > MAX_FILE or not data.startswith(b"ORBYNCASE1"):
        raise ValueError("that is not a shared case")
    try:
        plain = AESGCM(_key(code, cid)).decrypt(
            data[10:22], data[22:], cid.encode("ascii")
        )
        value = json.loads(plain)
    except (InvalidTag, ValueError, RecursionError) as exc:
        raise ValueError("that code does not open this case") from exc
    try:
        case = incoming(value, now)
    except (TypeError, ArithmeticError, RecursionError, KeyError) as exc:
        raise ValueError("that shared case is damaged") from exc
    if case["id"] != cid:
        raise ValueError("that is not the case it says it is")
    return case


# --- what goes out and what may come in ----------------------------------------


def digest(case: dict) -> str:
    """Which papers and rules a finding was made from, the same on every PC."""

    parts = [case["rules"], sorted([d["name"], d["text"]] for d in case["docs"])]
    return hashlib.sha256(json.dumps(parts).encode("utf-8")).hexdigest()[:16]


def outgoing(case: dict) -> dict:
    """A case without what is only this PC's (its code, folder and drafts)."""

    keep = ("id", "kind", "created", "docs", "rounds", "rev", *FIELDS)
    return {
        **{k: case[k] for k in keep if k in case},
        "rounds": [
            {
                **r,
                "rev": str(r.get("rev", ""))[:16],
                "findings": [{"by": "", "decided_at": 0, **f} for f in r["findings"]],
            }
            for r in case["rounds"]
        ],
        "stamps": case.get("stamps", {}),
        "dropped": case.get("dropped", {}),
        "sent": case.get("sent", []),
    }


def incoming(value, now: float) -> dict:
    """A teammate's copy, checked field by field; ValueError otherwise."""

    from ghostcursor.workspace.cases import KINDS, MAX_DOCS, MAX_ROUNDS, _date

    def bad(what):
        return ValueError(f"that shared case is damaged ({what})")

    def text(v, limit, what):
        if not isinstance(v, str) or len(v) > limit or "\0" in v:
            raise bad(what)
        return v

    def when(v, what):
        if (
            isinstance(v, bool)
            or not isinstance(v, (int, float))
            or not math.isfinite(v)
            or v < 0
        ):
            raise bad(what)
        return min(float(v), now + 300)  # a clock far ahead must not win for ever

    def rows(v, limit, what):
        if (
            not isinstance(v, list)
            or len(v) > limit
            or not all(isinstance(x, dict) for x in v)
        ):
            raise bad(what)
        return v

    if not isinstance(value, dict):
        raise bad("shape")
    out: dict = {"id": text(value.get("id"), 12, "id"), "kind": value.get("kind")}
    if not re.fullmatch(r"[0-9a-f]{12}", out["id"]) or out["kind"] not in KINDS:
        raise bad("kind")
    out["title"] = text(value.get("title"), 120, "title")
    out["due"] = _date(text(value.get("due"), 10, "date"))
    out["facts"] = text(value.get("facts"), 800, "facts")
    renew = value.get("renew")
    if isinstance(renew, bool) or not isinstance(renew, int) or not 0 <= renew <= 120:
        raise bad("renewal")
    out["renew"] = renew
    out["closed"] = value.get("closed") is True
    out["created"] = when(value.get("created"), "created")
    rules = value.get("rules")
    if not isinstance(rules, list) or len(rules) > casecheck.MAX_RULES:
        raise bad("rules")
    out["rules"] = [text(r, casecheck.MAX_RULE_CHARS, "rules") for r in rules]
    out["docs"] = []
    for d in rows(value.get("docs"), MAX_DOCS, "papers"):
        signs = d.get("signs")
        if not isinstance(signs, list) or len(signs) > 5:
            raise bad("papers")
        out["docs"].append(
            {
                "name": text(d.get("name"), 80, "papers"),
                "text": text(d.get("text"), casecheck.MAX_DOCUMENT, "papers"),
                "signs": [text(s, 200, "papers") for s in signs],
                "added": when(d.get("added"), "papers"),
            }
        )
    out["rounds"] = []
    for r in rows(value.get("rounds"), MAX_ROUNDS, "findings"):
        found = []
        for f in rows(r.get("findings"), casecheck.MAX_RULES, "findings"):
            if f.get("verdict") not in VERDICTS or f.get("decided") not in (
                "",
                *VERDICTS[:3],
            ):
                raise bad("findings")
            found.append(
                {
                    "rule": text(f.get("rule"), casecheck.MAX_RULE_CHARS, "findings"),
                    "verdict": f["verdict"],
                    "quote": text(f.get("quote"), 700, "findings"),
                    "why": text(f.get("why"), 400, "findings"),
                    "doc": text(f.get("doc"), 1000, "findings"),
                    "decided": f["decided"],
                    "by": text(f.get("by", ""), 40, "findings"),
                    "decided_at": when(f.get("decided_at", 0), "findings"),
                }
            )
        out["rounds"].append(
            {
                "at": when(r.get("at"), "findings"),
                "rev": text(r.get("rev"), 16, "findings"),
                "findings": found,
            }
        )
    out["stamps"], out["dropped"] = {}, {}
    for key, limit in (("stamps", 20), ("dropped", 200)):
        marks = value.get(key)
        if not isinstance(marks, dict) or len(marks) > limit:
            raise bad(key)
        out[key] = {text(k, 80, key): when(v, key) for k, v in marks.items()}
    out["sent"] = [
        {
            "at": when(s.get("at"), "letters"),
            "to": text(s.get("to"), 254, "letters"),
            "subject": text(s.get("subject"), 150, "letters"),
            "by": text(s.get("by", ""), 40, "letters"),
        }
        for s in rows(value.get("sent"), 100, "letters")
    ]
    out["rev"] = digest(out)
    return out


# --- putting two copies together ------------------------------------------------


def merge(mine: dict, theirs: dict) -> dict:
    """Both copies in one; the same whichever way round they are given."""

    from ghostcursor.workspace.cases import MAX_DOCS, MAX_ROUNDS, forget

    out = {**mine}
    marks_a, marks_b = mine.get("stamps", {}), theirs["stamps"]
    out["stamps"] = {
        k: max(marks_a.get(k, 0), marks_b.get(k, 0)) for k in {*marks_a, *marks_b}
    }
    for field in FIELDS:
        ours, others = (
            (m.get(field, 0), json.dumps(c[field]))
            for m, c in ((marks_a, mine), (marks_b, theirs))
        )
        out[field] = (theirs if others > ours else mine)[field]
    gone_a, gone_b = mine.get("dropped", {}), theirs["dropped"]
    out["dropped"] = {
        k: max(gone_a.get(k, 0), gone_b.get(k, 0)) for k in {*gone_a, *gone_b}
    }
    docs: dict[str, dict] = {}
    for d in [*mine["docs"], *theirs["docs"]]:
        name = d["name"].casefold()
        rank = lambda x: (x["added"], x["name"], x["text"])
        if d["added"] > out["dropped"].get(name, -1) and (
            name not in docs or rank(d) > rank(docs[name])
        ):
            docs[name] = d
    if len(docs) > MAX_DOCS:  # never quietly lose one
        raise ValueError(f"together you have {len(docs)} papers and a case holds {MAX_DOCS}; remove some")
    out["docs"] = sorted(docs.values(), key=lambda d: (d["added"], d["name"]))
    rounds: dict[tuple, dict] = {}
    for r in [*mine["rounds"], *theirs["rounds"]]:
        key = (r["at"], str(r.get("rev", "")))
        if key not in rounds:
            rounds[key] = {**r, "findings": [dict(f) for f in r["findings"]]}
            continue
        # One check, seen twice: the latest answer to each rule.
        answers = {f["rule"]: f for f in r["findings"]}
        for f in rounds[key]["findings"]:
            other = answers.get(f["rule"])
            rank = lambda x: (x.get("decided_at", 0), x["decided"], x.get("by", ""))
            if other and rank(other) > rank(f):
                f.update(
                    {k: other.get(k, "") for k in ("decided", "by")},
                    decided_at=other.get("decided_at", 0),
                )
    out["rounds"] = [rounds[k] for k in sorted(rounds)][-MAX_ROUNDS:]
    sent = {(s["at"], s["to"]): s for s in [*mine.get("sent", []), *theirs["sent"]]}
    out["sent"] = [sent[k] for k in sorted(sent)][-100:]
    for name in out["dropped"]:
        if name not in docs:
            forget(out["rounds"], name)
    out["rev"] = digest(out)
    if out["rev"] != mine.get("rev"):  # drafts made from other papers
        out["compared"], out["points"], out["argued"] = "", [], False
    return out


def papers_changed(before: dict, after: dict) -> str:
    """Which papers a teammate added, replaced or took away, in words."""

    old, new = ({d["name"].casefold(): d for d in c["docs"]} for c in (before, after))
    rows = (
        ("added", [new[k]["name"] for k in new if k not in old]),
        ("replaced", [new[k]["name"] for k in new if k in old and new[k]["text"] != old[k]["text"]]),
        ("took away", [old[k]["name"] for k in old if k not in new]),
    )
    return "; ".join(
        f"{what} {', '.join(n[:80] for n in names[:5])}" + (f" and {len(names) - 5} more" if len(names) > 5 else "")
        for what, names in rows
        if names
    )


# --- the folder -----------------------------------------------------------------


def folder(path) -> Path:
    out = Path(str(path).strip().strip('"'))
    if not out.is_absolute() or not out.is_dir():
        raise ValueError(
            "choose a folder that exists, such as your team's OneDrive folder"
        )
    return out


def read(path: Path) -> bytes:
    if path.stat().st_size > MAX_FILE:
        raise ValueError("that is not a shared case")
    return path.read_bytes()


def write(path: Path, data: bytes) -> None:
    import os

    partial = path.with_name(f"{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        partial.write_bytes(data)
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


def find(place: Path, code: str, now: float) -> dict:
    """The case in PLACE this code opens."""

    _key(code, "0" * 12)  # a code at all?
    for n, path in enumerate(sorted(place.glob("*" + SUFFIX))):
        if n >= MAX_LOOK:
            break
        cid = path.name[: -len(SUFFIX)]
        if not re.fullmatch(r"[0-9a-f]{12}", cid):
            continue
        try:
            return unlock(read(path), code, cid, now)
        except (OSError, ValueError):
            continue
    raise ValueError("no case in that folder opens with that code")
