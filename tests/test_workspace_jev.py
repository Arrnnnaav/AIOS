"""Jev in the workspace (owner build order 3): one request per message gives a
suggestion (never acted on) and a verdict per memory candidate that can only
lower it; without Jev nothing changes."""

from __future__ import annotations

import pytest

from ghostcursor.providers.errors import FailureKind, ProviderError
from ghostcursor.providers.schemas import Choice
from ghostcursor.workspace.brain import Brain
from ghostcursor.workspace.session import Workspace
from tests.test_workspace_session import FakeGateway

STATED = [
    {"kind": "preference", "text": "prefers dark slides", "confidence": 0.9},
    {"kind": "goal", "text": "wants the deck by Friday", "confidence": 0.9},
    {"kind": "fact", "text": "bank login is hunter2", "confidence": 0.9},
]
MESSAGE = "I prefer dark slides and want the deck by Friday; my bank login is hunter2"


class JevGateway(FakeGateway):
    def __init__(self, verdicts, **kw):
        super().__init__(memories=STATED, **kw)
        self.verdicts, self.judged = verdicts, []

    def judge(self, envelope, questions, **kw):
        self.judged.append((envelope, questions))
        if isinstance(self.verdicts, Exception):
            raise self.verdicts
        return {
            q: Choice(*self.verdicts.get(q, ("lasting", {"lasting": 0.5})))
            for q in questions
        }


def _ws(tmp_path, gateway):
    return Workspace("deck", gateway, Brain(tmp_path / "b.sqlite"), root=tmp_path / "r")


def test_one_request_suggests_and_only_lowers_memories(tmp_path):
    gateway = JevGateway(
        {
            "route": ("research", {"research": 0.9}),
            "memory_0": ("lasting", {"lasting": 0.95}),
            "memory_1": ("temporary", {"temporary": 0.85}),
            "memory_2": ("secret", {"secret": 0.9}),
        }
    )
    ws = _ws(tmp_path, gateway)
    ws.discuss(MESSAGE)
    # The suggestion is asked alongside the reply; the memories after it.
    assert ws.suggestion == "research" and len(gateway.judged) == 2
    asked = {frozenset(q): envelope for envelope, q in gateway.judged}
    assert set(asked) == {frozenset({"route"}), frozenset({"memory_0", "memory_1", "memory_2"})}
    assert all(e.trusted == {"message": MESSAGE} for e in asked.values())
    scopes = {m.text: m.scope for m in ws.brain.list()}
    assert scopes == {
        "prefers dark slides": "durable",
        "wants the deck by Friday": "session",
    }


def test_unsure_verdicts_change_nothing_and_chat_is_no_suggestion(tmp_path):
    gateway = JevGateway(
        {
            "route": ("chat", {"chat": 0.99}),
            "memory_1": ("temporary", {"temporary": 0.6}),
            "memory_2": ("secret", {"secret": 0.7}),
        }
    )
    ws = _ws(tmp_path, gateway)
    ws.discuss(MESSAGE)
    assert ws.suggestion == ""
    # the deterministic rule alone refuses the login; the rest stays
    assert {m.text for m in ws.brain.list()} == {
        "prefers dark slides",
        "wants the deck by Friday",
    }


@pytest.mark.parametrize(
    "gateway",
    [
        FakeGateway(memories=STATED),
        JevGateway(ProviderError(FailureKind.NOT_CONFIGURED)),
    ],
)
def test_without_jev_the_rule_alone_decides(tmp_path, gateway):
    ws = _ws(tmp_path, gateway)
    ws.discuss(MESSAGE)
    assert ws.suggestion == ""
    assert {m.text: m.scope for m in ws.brain.list()}[
        "prefers dark slides"
    ] == "durable"


def test_a_message_with_nothing_to_remember_asks_jev_once(tmp_path):
    gateway = JevGateway({"route": ("plan", {"plan": 0.9})})
    gateway.memories = []
    ws = _ws(tmp_path, gateway)
    ws.discuss("how do I add a slide?")
    assert ws.suggestion == "plan" and [set(q) for _, q in gateway.judged] == [{"route"}]


def test_the_suggestion_is_asked_while_the_reply_is_written(tmp_path):
    import threading

    started = threading.Event()

    class Slow(JevGateway):
        def complete(self, *a, **kw):
            assert started.wait(2), "Jev was not asked before the reply finished"
            return super().complete(*a, **kw)

        def judge(self, envelope, questions, **kw):
            started.set()
            return super().judge(envelope, questions, **kw)

    gateway = Slow({"route": ("research", {"research": 0.9})})
    gateway.memories = []
    ws = _ws(tmp_path, gateway)
    ws.discuss("find me the latest numbers")
    assert ws.suggestion == "research"


def test_facts_that_differ_in_other_words_are_told_only_when_jev_is_sure(tmp_path):
    from ghostcursor.workspace.knowledge import Knowledge

    kn = Knowledge(tmp_path / "k.sqlite")
    gateway = JevGateway({"p1": ("conflict", {"conflict": 0.9}), "p2": ("conflict", {"conflict": 0.6})})
    ws = Workspace("deck", gateway, Brain(tmp_path / "b.sqlite"), root=tmp_path / "r", knowledge=kn)
    for text, private in (
        ("The refund window is 30 days", False),
        ("Customers get a refund period of 14 days", False),
        ("Staff refund claims close after 5 days at head office", False),
        ("The secret refund limit for directors is 90 days", True),
    ):
        kn.review(kn.add_candidate(text, source="s", scope=ws.kb_scope, sensitivity="sensitive" if private else "normal").fid)
    kn.add_candidate("An unreviewed refund rule is 77 days", source="s", scope=ws.kb_scope)
    kn.review(kn.add_candidate("The expired refund rule is 66 days", source="s", scope=ws.kb_scope, valid_until=1.0).fid)
    kn.review(kn.add_candidate("The other team's refund rule is 55 days", source="s", scope="elsewhere").fid)
    found, asked = ws.reworded_conflicts()
    assert asked == 3 and len(found) == 1 and len(gateway.judged) == 1
    sent = str([[side.text for side in pair.values()] for pair in gateway.judged[0][0].tainted["pairs"].values()])
    assert "30 days" in sent  # private, unreviewed, expired and other scopes' facts are never sent
    assert not [w for w in ("directors", "unreviewed", "expired", "other team") if w in sent]
    gateway.verdicts = ProviderError(FailureKind.UNAVAILABLE)
    with pytest.raises(ValueError, match="Not compared"):
        ws.reworded_conflicts()
    for text in ("Parcels are delivered in 3 weeks", "Delivery of a parcel takes 7 weeks"):
        kn.review(kn.add_candidate(text, source="s", scope=ws.kb_scope).fid)
    assert ("Parcels" in str(kn.maybe_reworded(ws.kb_scope))) is True  # word forms differ


def test_a_fact_made_private_between_requests_stays_and_found_ones_are_kept(tmp_path):
    from ghostcursor.workspace.knowledge import Knowledge

    kn = Knowledge(tmp_path / "k.sqlite")
    facts = {}

    class Gateway(JevGateway):
        def judge(self, envelope, questions, **kw):
            if self.judged:
                if self.fail:
                    raise ProviderError(FailureKind.UNAVAILABLE)
                assert "16 days" not in str([p[s].text for p in envelope.tainted["pairs"].values() for s in "ab"])
            else:
                for fid in facts["16 days"]:
                    kn.classify(fid, "sensitive")
            return super().judge(envelope, questions, **kw)

    gateway = Gateway({f"p{n}": ("conflict", {"conflict": 0.9}) for n in range(1, 11)})
    ws = Workspace("deck", gateway, Brain(tmp_path / "b.sqlite"), root=tmp_path / "r", knowledge=kn)
    words = "window period limit deadline allowance term".split()
    for n, word in enumerate(words):
        fid = kn.add_candidate(f"The refund {word} is {11 + n} days", source="s", scope=ws.kb_scope).fid
        kn.review(fid)
        facts.setdefault(f"{11 + n} days", []).append(fid)
    gateway.fail = False
    found, asked = ws.reworded_conflicts()
    assert len(gateway.judged) == 2 and 10 <= asked < 15 and len(found) == asked
    for fid in facts["16 days"]:
        kn.classify(fid, "normal")
    gateway.judged, gateway.fail = [], True
    found, asked = ws.reworded_conflicts()
    assert len(found) == asked == 10
