"""A typing step is seen to take effect by the LENGTH of the chosen field's
value changing (latency: no 2 s settle and no Jev check when the change is
seen). Only the length is read and kept, never the text; password fields
and other control types are never read; the model never sees it (rule 6)."""

from __future__ import annotations

from types import SimpleNamespace

from ghostcursor.harness import uia_reader
from ghostcursor.harness.teach import ACT_SETTLE_S, ModelTeachSession, typed_into
from ghostcursor.providers import ExpectedChange, PlanStep, TeachPlan
from tests.test_harness_act import Clock
from tests.test_harness_teach import FakeGateway, SyncSlot, _c, _choice, _frame


class _Element:
    def __init__(self, value):
        self.value, self.asked = value, []

    def GetCurrentPropertyValue(self, property_id):  # noqa: N802 (COM name)
        self.asked.append(property_id)
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


def _info(value):
    return SimpleNamespace(element=_Element(value))


def test_only_the_length_of_an_edit_or_combo_box_value_is_read():
    assert uia_reader._value_len(_info("secret text"), "Edit", False) == 11
    assert uia_reader._value_len(_info("abc"), "ComboBox", False) == 3
    assert uia_reader._value_len(_info(""), "Edit", False) == 0


def test_passwords_other_types_and_odd_values_are_never_read():
    for info, kind, password in [
        (_info("hunter2"), "Edit", True),  # a password field is not even asked
        (_info("doc"), "Document", False),  # a document body can be huge
        (_info("x"), "Button", False),
    ]:
        assert uia_reader._value_len(info, kind, password) is None
        assert info.element.asked == []
    assert uia_reader._value_len(_info(RuntimeError("gone")), "Edit", False) is None
    assert uia_reader._value_len(_info(object()), "Edit", False) is None  # COM sentinel


def _field(n, rid=2):
    return _c(rid, "Title", "Edit", rect=(10, 100, 200, 130), value_len=n)


def test_the_length_reaches_the_frame_but_never_the_model():
    frame = _frame([_field(5)])
    assert frame.candidates[0].value_len == 5
    shown = frame.model_view()["candidates"][frame.candidates[0].cid]
    assert set(shown) == {"window", "type", "name", "region"}


def test_typed_into_needs_the_same_field_read_both_times_and_a_new_length():
    before = _frame([_field(5)]).candidates[0]
    assert typed_into(before, _frame([_field(7)], frame_id=2))
    assert not typed_into(before, _frame([_field(5)], frame_id=2))  # unchanged
    assert not typed_into(before, _frame([_field(None)], frame_id=2))  # unread now
    assert not typed_into(before, _frame([_field(7, rid=3)], frame_id=2))  # another field
    unread = _frame([_field(None)]).candidates[0]
    assert not typed_into(unread, _frame([_field(7)], frame_id=2))  # no baseline


def test_a_typing_step_completes_as_soon_as_its_field_grows():
    plan = TeachPlan((PlanStep('Type the title into "Title"', ExpectedChange.TITLE_CHANGES, "type", "Q3"),))
    clock = Clock()
    session = ModelTeachSession(
        "g", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=clock,
        act=lambda step, target: "typed",
    )  # fmt: skip
    session.tick(_frame([_field(5)]))  # plan; asks approval
    session.tick(_frame([_field(5)]), confirm=True)  # chosen and typed
    clock.now = 0.3  # long before ACT_SETTLE_S
    assert clock.now < ACT_SETTLE_S
    session.tick(_frame([_field(7)], frame_id=2))
    assert session.completed == [(1, "observed the typed text land")]


def test_a_click_step_does_not_count_a_length_change():
    plan = TeachPlan((PlanStep('Click "Title"', ExpectedChange.TITLE_CHANGES),))
    clock = Clock()
    session = ModelTeachSession(
        "g", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=clock,
        act=lambda step, target: "clicked",
    )  # fmt: skip
    session.tick(_frame([_field(5)]))
    session.tick(_frame([_field(5)]), confirm=True)
    clock.now = 0.3
    session.tick(_frame([_field(7)], frame_id=2))
    assert session.completed == []


def test_teach_moves_on_as_soon_as_the_person_types_into_the_field():
    plan = TeachPlan((PlanStep('Type the title into "Title"', ExpectedChange.TITLE_CHANGES, "type", "Q3"),))
    session = ModelTeachSession("g", FakeGateway(plan, [_choice("c1")]), SyncSlot(), clock=Clock())
    session.tick(_frame([_field(5)]))  # plan, then the pointer at the field
    session.tick(_frame([_field(5)]))
    session.tick(_frame([_field(9)], frame_id=2))  # the person typed
    assert session.completed == [(1, "observed the typed text land")]


def test_a_tall_edit_is_a_document_body_and_its_value_is_not_read():
    big = _info("x" * 5000)  # readable: only the height keeps it unread
    assert uia_reader._value_len(big, "Edit", False, (0, 0, 800, 600)) is None
    assert uia_reader._value_len(_info("abc"), "Edit", False, (0, 0, 300, 30)) == 3
