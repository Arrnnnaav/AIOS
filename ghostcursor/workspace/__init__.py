"""The solo MVP workspace (docs/orbyn-plan/MVP.md, D173): one goal, with
Point, Research, Remember, Discuss, Plan and Teach around it. Every contract
here is data: none of it can select, authorize or execute anything."""


def keep_damaged(path) -> None:
    """Before a JSON store is replaced: one that cannot be parsed was read as
    empty, so its bytes are kept beside it as ``<name>.damaged``."""

    import json
    import shutil

    if path.suffix != ".json" or not path.exists():
        return
    try:
        json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        shutil.copyfile(path, path.with_name(path.name + ".damaged"))


def write_atomic(path, text: str) -> None:
    """Write ``text`` whole or not at all: a crash mid-write must not leave a
    truncated file that the next load reads as empty and the next save wipes."""

    import os
    from pathlib import Path

    path = Path(path)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(text, encoding="utf-8", newline="\n")
    keep_damaged(path)
    os.replace(partial, path)
