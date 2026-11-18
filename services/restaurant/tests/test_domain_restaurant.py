"""Domain rules of restaurant registration (SAD 4.2, 8.2)."""

import pytest

from restaurant_service.domain.restaurant import (
    RESTAURANT_ID_PATTERN,
    InvalidRestaurantError,
    RestaurantStatus,
    new_restaurant_id,
    register,
)


def test_register_returns_an_active_restaurant_whose_id_is_the_tenant_id() -> None:
    restaurant = register("  کافه نارنج  ", "basic", "rest_42")

    assert restaurant.id == "rest_42"
    assert restaurant.tenant_id == "rest_42"
    assert restaurant.name == "کافه نارنج"
    assert restaurant.plan == "basic"
    assert restaurant.status is RestaurantStatus.ACTIVE


def test_register_generates_an_opaque_url_safe_id() -> None:
    first = register("Naranj", "basic")
    second = register("Naranj", "basic")

    assert RESTAURANT_ID_PATTERN.fullmatch(first.id)
    assert first.id != second.id
    assert RESTAURANT_ID_PATTERN.fullmatch(new_restaurant_id())


def test_registered_event_data_matches_the_v1_payload() -> None:
    restaurant = register("Naranj", "pro_plus", "rest_7")

    assert restaurant.registered_event_data() == {
        "restaurant_id": "rest_7",
        "name": "Naranj",
        "plan": "pro_plus",
    }


def test_name_of_exactly_200_characters_is_accepted() -> None:
    assert len(register("x" * 200, "basic").name) == 200


@pytest.mark.parametrize("name", ["", "   ", "x" * 201])
def test_invalid_name_is_rejected(name: str) -> None:
    with pytest.raises(InvalidRestaurantError):
        register(name, "basic")


@pytest.mark.parametrize("plan", ["", "Basic", "1basic", "basic plan", "b" * 33])
def test_invalid_plan_code_is_rejected(plan: str) -> None:
    with pytest.raises(InvalidRestaurantError):
        register("Naranj", plan)


@pytest.mark.parametrize("restaurant_id", ["", "rest 42", "rest/42", "r" * 65])
def test_invalid_explicit_id_is_rejected(restaurant_id: str) -> None:
    with pytest.raises(InvalidRestaurantError):
        register("Naranj", "basic", restaurant_id)
