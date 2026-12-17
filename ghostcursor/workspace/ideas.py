"""Ideas for you (Muse-style proactive offers, from local signals only).

Open to-dos become "show me how" offers and upcoming calendar events become
"get a brief" offers. Each is only an offer: pressing it fills the message
box or starts read-only research, as the person could themselves. Nothing
here plans, acts or sends anything.
"""

from __future__ import annotations

from ghostcursor.providers.envelope import Tainted

#: How many ideas are shown at once.
LIMIT = 4


def _key(kind: str, text: str) -> str:
    return f"{kind}:{' '.join(text.casefold().split())}"


def build(*, todos, events, now: str = "", dismissed=frozenset()) -> list[dict]:
    """Offers from open ``todos`` ((id, done, text)) and ``events`` (from
    connectors.agenda) that start after ``now`` (ISO minutes), minus
    ``dismissed`` keys; at most LIMIT."""

    out: list[dict] = []
    for _tid, done, text in todos:
        text = " ".join(str(text).split())[:200]
        key = _key("todo", text)
        if done or not text or key in dismissed:
            continue
        out.append({"key": key, "kind": "guide", "text": text, "offer": "Want me to show you how to do this?"})
    for event in events:
        if not isinstance(event, dict):
            continue
        title = " ".join(str(event.get("title", "")).split())[:200]
        start = str(event.get("start", ""))
        key = _key("event", title)
        if not title or title == "(no title)" or key in dismissed:
            continue
        if not start[:4].isdigit() or (now and start <= now):  # malformed, or already begun
            continue
        out.append(
            {
                "key": key,
                "kind": "research",
                "text": title,
                # Anyone who sends an invite sets its title: scrubbed (secrets,
                # control characters) and quoted as a name, never an instruction.
                "question": "Background I should know before the meeting titled "
                f"\"{Tainted.of('calendar_title', title).text.replace(chr(34), chr(39))}\"",
                "offer": "Want a short brief with sources before it starts?",
            }
        )
    return out[:LIMIT]
