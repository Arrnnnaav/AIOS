"""A small decision model from a person's own examples, on this computer (YC
Winter 2027: "Vertical Foundation Models" -- a typed answer and how sure it
is, from a handful of examples, without training; and "Own Your
Intelligence"). Not a foundation model: an embedding model already on this
computer (Ollama) turns each text into numbers and the nearest examples vote.

One CSV, columns text and label. Rows with a label are the examples; rows
without one are decided. It first tests itself on its own examples, each
hidden in turn, and says how that compares with always giving the commonest
answer, so a person can see whether to trust it at all.
"""

from __future__ import annotations

import math
from collections import Counter

from ghostcursor.workspace.worksheets import _cell, _table, read_rows

MIN_EXAMPLES, MAX_TEXTS, MAX_LABELS = 6, 500, 20
NEAREST, SURE = 5, 0.7
#: Embedding models, best first; whichever is installed is used.
MODELS = ("embeddinggemma", "nomic-embed-text", "mxbai-embed-large", "all-minilm")
URL = "http://127.0.0.1:11434"  # this computer only


def embed_here(
    texts: list[str], *, cancelled=lambda: False, transport=None
) -> list[list[float]]:
    """Vectors from the local Ollama; ValueError (shown as is) without one."""

    import httpx

    try:
        # trust_env off: a proxy set in the environment never sees the text.
        with httpx.Client(
            base_url=URL, timeout=60, trust_env=False, transport=transport
        ) as client:
            installed = [
                m["name"]
                for m in client.get("/api/tags").raise_for_status().json()["models"]
            ]
            model = next(
                (n for want in MODELS for n in installed if n.split(":")[0] == want and "cloud" not in n),
                None,
            )
            if model is None:
                raise ValueError(
                    "install an embedding model first: ollama pull nomic-embed-text"
                )
            out: list[list[float]] = []
            for at in range(0, len(texts), 32):
                if cancelled():
                    raise ValueError("Stopped.")
                got = client.post(
                    "/api/embed", json={"model": model, "input": texts[at : at + 32]}
                )
                out += got.raise_for_status().json()["embeddings"]
    except (httpx.HTTPError, KeyError, TypeError) as exc:
        raise ValueError(
            "the model on this computer did not answer: start Ollama"
        ) from exc
    if len(out) != len(texts) or not all(
        isinstance(v, list) and v and len(v) == len(out[0]) and all(isinstance(x, (int, float)) for x in v)
        for v in out
    ):
        raise ValueError("the model on this computer gave an incomplete answer")
    return out


def _unit(vector) -> list[float]:
    size = math.sqrt(sum(x * x for x in vector)) or 1.0
    return [x / size for x in vector]


def vote(query, examples) -> tuple[str, float]:
    """(label, share of the vote) from the nearest (vector, label) examples."""

    scored = sorted(
        ((sum(a * b for a, b in zip(query, v)), label) for v, label in examples),
        reverse=True,
    )[:NEAREST]
    top = scored[0][0]
    weights: Counter = Counter()
    for score, label in scored:
        weights[label] += math.exp((score - top) / 0.1)
    label, weight = max(weights.items(), key=lambda kv: (kv[1], kv[0]))
    return label, weight / sum(weights.values())


def decide(text: str, *, embed=embed_here, cancelled=lambda: False) -> str:
    rows = read_rows(text, ("text", "label"))
    rows = [(r["text"][:1000], r["label"]) for r in rows if r["text"]]
    if len(rows) > MAX_TEXTS:
        raise ValueError(f"at most {MAX_TEXTS} rows")
    known = [r for r in rows if r[1]]
    new = [r for r in rows if not r[1]]
    labels = Counter(label for _, label in known)
    if len(known) < MIN_EXAMPLES or len(labels) < 2:
        raise ValueError(
            f"give at least {MIN_EXAMPLES} labelled rows with two or more different labels"
        )
    if len(labels) > MAX_LABELS:
        raise ValueError(f"at most {MAX_LABELS} different labels")
    vectors = [
        _unit(v) for v in embed([t for t, _ in known + new], cancelled=cancelled)
    ]
    examples = [(v, label) for v, (_, label) in zip(vectors, known)]
    # Each example judged by the others only: a fair test on little data.
    right = 0
    for n, (vector, label) in enumerate(examples):
        if cancelled():
            raise ValueError("Stopped.")
        right += vote(vector, examples[:n] + examples[n + 1 :])[0] == label
    score, plain = right / len(known), max(labels.values()) / len(known)
    out = [
        "# Decisions",
        "",
        f"Tested on its own {len(known)} examples, each hidden in turn: **{score:.0%} right**. "
        f'Always answering "{_cell(labels.most_common(1)[0][0])}" would be {plain:.0%}.',
        "",
    ]
    if score <= plain:
        out += [
            "**Do not rely on it**: these examples do not teach it anything yet. Add more, or clearer ones.",
            "",
        ]
    if new:
        table, unsure = [], 0
        for (words, _), vector in zip(new, vectors[len(known) :]):
            label, share = vote(vector, examples)
            sure = share >= SURE and score > plain  # a model that fails its own test decides nothing
            unsure += not sure
            table.append(
                (
                    words,
                    label if sure else f"ask a person ({label}?)",
                    f"{share:.0%}",
                )
            )
        out += _table(("Text", "Answer", "Vote"), table)
        out += [
            "",
            f"{unsure} of {len(new)} left for a person. Vote is how far the nearest examples agree, not a tested probability.",
        ]
    else:
        out.append("Add rows with an empty label to have them decided.")
    return "\n".join(out) + "\n"


EXAMPLE = (
    "text,label\nMy card was charged twice,billing\nThe invoice total is wrong,billing\n"
    "I was billed after cancelling,billing\nThe app crashes when I open it,fault\n"
    "The screen goes blank on start,fault\nIt freezes after the update,fault\n"
    "Why did you take money two times?,\n"
)
