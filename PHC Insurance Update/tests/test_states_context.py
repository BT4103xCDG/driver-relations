import pytest

from cdg_common.adapters import FmsInsClient, Mailbox
from cdg_common.cases import IllegalTransition
from dr10 import states


def test_context_wires_interfaces_not_concrete_classes(ctx):
    assert isinstance(ctx.fms, FmsInsClient) and isinstance(ctx.mailbox, Mailbox) and not hasattr(ctx, "sms")
    assert str(ctx.run_date) == "2026-10-25"
    assert ctx.config.threshold("tau") is None and ctx.config.threshold("llm_max_chars") == 3500
    assert ctx.config.reminder_steps("dr10")[0]["offset_days"] == 30


def test_happy_path_and_illegal_transitions(ctx):
    book = ctx.casebook()
    book.open_case("C1", "SMH3292H")
    for status in (states.REMINDED, states.DOC_RECEIVED, states.AUTO_VERIFIED, states.FMS_UPDATED, states.CLOSED):
        book.transition("C1", status)
    with pytest.raises(IllegalTransition):
        book.transition("C1", states.DOC_RECEIVED)      # CLOSED is terminal


@pytest.mark.parametrize("source,target", [
    (states.NEW, states.FMS_UPDATED), (states.REMINDED, states.AUTO_VERIFIED), (states.RESUBMISSION_REQUESTED, states.FMS_UPDATED),
])
def test_cannot_skip_verification(ctx, source, target):
    book = ctx.casebook()
    book.open_case("C1", "X", status=source)
    with pytest.raises(IllegalTransition):
        book.transition("C1", target)


def test_a_new_document_can_arrive_in_any_open_state(ctx):
    for status in states.OPEN_STATES:
        book = ctx.casebook()
        book.open_case(f"C-{status}", "X", status=status)
        book.transition(f"C-{status}", states.DOC_RECEIVED)
