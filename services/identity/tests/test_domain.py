"""Domain rules of the member customer (SAD 4.2; `Customer` and `Channel` in identity.yaml)."""

from datetime import UTC, datetime

import pytest

from identity_service.domain.customer import (
    ChannelIdentity,
    Customer,
    IdentifiedCustomer,
    InvalidCustomerError,
)

NOW = datetime(2026, 11, 13, 9, 40, 12, tzinfo=UTC)


@pytest.mark.parametrize("channel", ["bale", "web", "a", "web_chat2", "a" + "b" * 31])
def test_channel_identity_accepts_open_channel_names(channel: str) -> None:
    assert ChannelIdentity(channel, "98123456").channel == channel


@pytest.mark.parametrize("channel", ["", "Bale", "1bale", "bale-bot", "a" + "b" * 32, "_x"])
def test_channel_identity_rejects_invalid_channel(channel: str) -> None:
    with pytest.raises(InvalidCustomerError, match="channel"):
        ChannelIdentity(channel, "98123456")


@pytest.mark.parametrize("external_user_id", ["", "x" * 129])
def test_channel_identity_rejects_external_user_id_length(external_user_id: str) -> None:
    with pytest.raises(InvalidCustomerError, match="external_user_id"):
        ChannelIdentity("bale", external_user_id)


def test_channel_identity_accepts_boundary_lengths() -> None:
    assert ChannelIdentity("bale", "x").external_user_id == "x"
    assert len(ChannelIdentity("bale", "x" * 128).external_user_id) == 128


def test_channel_identities_compare_by_value() -> None:
    assert ChannelIdentity("bale", "1") == ChannelIdentity("bale", "1")
    assert ChannelIdentity("bale", "1") != ChannelIdentity("web", "1")


def _customer(**overrides: object) -> Customer:
    fields: dict[str, object] = {
        "customer_id": "cus_9001",
        "tenant_id": "rest_42",
        "display_name": "علی",
        "registered_at": NOW,
    }
    return Customer(**(fields | overrides))  # type: ignore[arg-type]


def test_customer_is_valid_with_contract_values() -> None:
    customer = _customer()
    assert customer.tenant_id == "rest_42"
    assert customer.display_name == "علی"


def test_customer_display_name_may_be_unknown() -> None:
    assert _customer(display_name=None).display_name is None


def test_customer_display_name_is_at_most_100_characters() -> None:
    assert _customer(display_name="ن" * 100)
    with pytest.raises(InvalidCustomerError, match="display_name"):
        _customer(display_name="ن" * 101)


@pytest.mark.parametrize("field", ["customer_id", "tenant_id"])
@pytest.mark.parametrize("value", ["", "has space", "x" * 65, "a/b"])
def test_customer_ids_must_be_opaque_url_safe_ids(field: str, value: str) -> None:
    with pytest.raises(InvalidCustomerError, match=field):
        _customer(**{field: value})


def test_customer_registered_at_must_be_timezone_aware() -> None:
    with pytest.raises(InvalidCustomerError, match="registered_at"):
        _customer(registered_at=datetime(2026, 11, 13, 9, 40, 12))


def test_one_customer_may_be_identified_through_several_channels() -> None:
    customer = _customer()
    bale = IdentifiedCustomer(customer, ChannelIdentity("bale", "98123456"))
    web = IdentifiedCustomer(customer, ChannelIdentity("web", "w-ali-1"))
    assert bale.customer == web.customer
    assert bale != web
