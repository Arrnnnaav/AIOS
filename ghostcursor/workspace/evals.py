"""Test a model on this team's own saved workflows (YC Winter 2027: "Own Your
Intelligence" -- workflows become evals). Each saved skill is a case: the
model is asked how to do it and its steps are compared with the saved ones.
It is how a team learns whether the model on their own computer is good
enough to switch to, with their work instead of a public benchmark."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

from ghostcursor.providers import Envelope, FailureKind, ProviderError
from ghostcursor.providers.gateway import PLAN_SYSTEM_PROMPT
from ghostcursor.providers.schemas import TEACH_PLAN_SCHEMA, parse_teach_plan

MAX_CASES = 20
MATCH = 75  # rapidfuzz 0-100; a rough word match, not a judgement of meaning


@dataclass(frozen=True)
class Case:
    name: str
    score: float | None  # share of the saved steps the model produced; None: no answer
    seconds: float
    detail: str = ""


def score(expected: list[str], got: list[str]) -> float:
    """Share of EXPECTED steps found in GOT, in order, each used once."""

    from rapidfuzz import fuzz

    def words(step: str) -> str:
        return " ".join(re.findall(r"\w+", step.casefold()))

    def same(want: str, have: str) -> bool:
        # A recorded step names its control in quotes: the model did the step
        # if it names that control, however it words the rest (live run 10
        # Dec: whole sentences never matched a recorded step).
        named = re.findall(r'"([^"]+)"', want)
        if named and all(words(n) for n in named):
            return all(f" {words(n)} " in f" {words(have)} " for n in named)
        return fuzz.token_set_ratio(words(want), words(have)) >= MATCH

    if not expected:
        return 0.0
    # Longest in-order match, so one step out of place costs one step.
    best = [0] * (len(got) + 1)
    for want in expected:
        row = [0]
        for i, have in enumerate(got, 1):
            hit = best[i - 1] + same(want, have)
            row.append(max(hit, best[i], row[i - 1]))
        best = row
    return best[-1] / len(expected)


def run(gateway, cases, *, providers=None, cancelled=lambda: False, say=lambda _: None, clock=time.monotonic) -> list[Case]:
    """Ask for each (name, expected steps); a case with no answer scores None
    and is reported as such, never counted as a wrong answer or left out."""

    out = []
    cases = list(cases)[:MAX_CASES]
    for n, (name, expected) in enumerate(cases, 1):
        if cancelled():
            break
        say(f"Test {n} of {len(cases)}: {name}")
        started = clock()
        try:
            plan = gateway.complete(
                Envelope(task="teach", trusted={"goal": f"How do I {name}?"}),
                PLAN_SYSTEM_PROMPT,
                TEACH_PLAN_SCHEMA,
                parse_teach_plan,
                deadline_s=90.0,
                cancelled=cancelled,
                purpose="testing a model",
                providers=providers,
            )
        except ProviderError as exc:
            if exc.kind in (FailureKind.CANCELLED, FailureKind.BUDGET_EXCEEDED):
                break
            out.append(Case(name, None, clock() - started, exc.kind.value))
            continue
        out.append(Case(name, score(expected, [s.instruction for s in plan.steps]), clock() - started))
    return out


def summary(label: str, results: list[Case]) -> str:
    answered = [c for c in results if c.score is not None]
    if not answered:
        return f"{label}: no answer to any of {len(results)} tests"
    mean = sum(c.score for c in answered) / len(answered)
    pace = sum(c.seconds for c in answered) / len(answered)
    return (
        f"{label}: {mean:.0%} of your saved steps found in its answers, "
        f"{len(answered)} of {len(results)} tests answered, {pace:.1f} s each"
    )
