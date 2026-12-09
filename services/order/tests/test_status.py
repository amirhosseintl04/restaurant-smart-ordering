"""Order lifecycle rules of SAD 10.5."""

import itertools

import pytest

from order_service.domain.status import (
    MAX_REASON_LENGTH,
    Actor,
    CancelNotAllowedError,
    InvalidTransitionError,
    OrderNotEditableError,
    OrderStatus,
    ReasonRequiredError,
    StatusChange,
    advance,
    allowed_targets,
    cancel,
    ensure_editable,
    is_editable,
    transition,
)

S = OrderStatus
FORWARD_PAIRS = {
    (S.CREATED, S.ACCEPTED),
    (S.ACCEPTED, S.PREPARING),
    (S.PREPARING, S.READY),
    (S.READY, S.DELIVERED),
}


@pytest.mark.parametrize(("current", "target"), sorted(FORWARD_PAIRS))
def test_staff_moves_forward(current: OrderStatus, target: OrderStatus) -> None:
    assert advance(current, target, Actor.STAFF) == StatusChange(current, target, Actor.STAFF)


@pytest.mark.parametrize(("current", "target"), sorted(FORWARD_PAIRS))
def test_customer_never_moves_forward(current: OrderStatus, target: OrderStatus) -> None:
    with pytest.raises(InvalidTransitionError):
        advance(current, target, Actor.CUSTOMER)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (c, t)
        for c, t in itertools.product(S, S)
        if (c, t) not in FORWARD_PAIRS and t is not S.CANCELLED
    ],
)
def test_other_forward_moves_are_rejected(current: OrderStatus, target: OrderStatus) -> None:
    with pytest.raises(InvalidTransitionError) as info:
        advance(current, target, Actor.STAFF)
    assert (info.value.current, info.value.target) == (current, target)


def test_advance_to_cancelled_is_not_a_forward_move() -> None:
    with pytest.raises(InvalidTransitionError):
        advance(S.CREATED, S.CANCELLED, Actor.STAFF)


def test_customer_cancels_created_without_reason() -> None:
    assert cancel(S.CREATED, Actor.CUSTOMER) == StatusChange(
        S.CREATED, S.CANCELLED, Actor.CUSTOMER, None
    )


def test_customer_reason_is_kept_and_trimmed() -> None:
    assert cancel(S.CREATED, Actor.CUSTOMER, "  دیر شد ").reason == "دیر شد"


def test_customer_blank_reason_becomes_none() -> None:
    assert cancel(S.CREATED, Actor.CUSTOMER, "   ").reason is None


@pytest.mark.parametrize("current", [S.CREATED, S.ACCEPTED])
def test_staff_cancels_with_reason(current: OrderStatus) -> None:
    change = cancel(current, Actor.STAFF, "مواد اولیه تمام شد")
    assert change == StatusChange(current, S.CANCELLED, Actor.STAFF, "مواد اولیه تمام شد")


@pytest.mark.parametrize("current", [S.CREATED, S.ACCEPTED])
@pytest.mark.parametrize("reason", [None, "", "  "])
def test_staff_needs_a_reason(current: OrderStatus, reason: str | None) -> None:
    with pytest.raises(ReasonRequiredError):
        cancel(current, Actor.STAFF, reason)


def test_reason_too_long_is_rejected() -> None:
    with pytest.raises(ReasonRequiredError):
        cancel(S.ACCEPTED, Actor.STAFF, "x" * (MAX_REASON_LENGTH + 1))
    assert cancel(S.ACCEPTED, Actor.STAFF, "x" * MAX_REASON_LENGTH).reason


def test_customer_cannot_cancel_after_acceptance() -> None:
    with pytest.raises(CancelNotAllowedError) as info:
        cancel(S.ACCEPTED, Actor.CUSTOMER, "please")
    assert (info.value.status, info.value.actor) == (S.ACCEPTED, Actor.CUSTOMER)


@pytest.mark.parametrize("current", [S.PREPARING, S.READY, S.DELIVERED, S.CANCELLED])
@pytest.mark.parametrize("actor", list(Actor))
def test_nobody_cancels_late_or_terminal_orders(current: OrderStatus, actor: Actor) -> None:
    with pytest.raises(CancelNotAllowedError):
        cancel(current, actor, "reason")


def test_transition_dispatches() -> None:
    assert transition(S.CREATED, S.ACCEPTED, Actor.STAFF).to_status is S.ACCEPTED
    assert transition(S.CREATED, S.CANCELLED, Actor.CUSTOMER).to_status is S.CANCELLED
    with pytest.raises(InvalidTransitionError):
        transition(S.DELIVERED, S.READY, Actor.STAFF)


def test_allowed_targets() -> None:
    assert allowed_targets(S.CREATED) == {S.ACCEPTED, S.CANCELLED}
    assert allowed_targets(S.ACCEPTED) == {S.PREPARING, S.CANCELLED}
    assert allowed_targets(S.PREPARING) == {S.READY}
    assert allowed_targets(S.READY) == {S.DELIVERED}
    assert allowed_targets(S.DELIVERED) == frozenset()
    assert allowed_targets(S.CANCELLED) == frozenset()


def test_only_created_is_editable() -> None:
    assert [s for s in S if is_editable(s)] == [S.CREATED]
    ensure_editable(S.CREATED)
    for status in S:
        if status is not S.CREATED:
            with pytest.raises(OrderNotEditableError) as info:
                ensure_editable(status)
            assert info.value.status is status
