"""Use case `GetCustomerByChannel` with an in-memory repository (SAD 6.1, 8.2, 11.3)."""

import asyncio
from datetime import UTC, datetime

import pytest

from identity_service.application.get_customer_by_channel import GetCustomerByChannel
from identity_service.domain.customer import (
    ChannelIdentity,
    Customer,
    CustomerNotFoundError,
    InvalidCustomerError,
)

ALI = Customer(
    customer_id="cus_9001",
    tenant_id="rest_42",
    identity=ChannelIdentity("bale", "98123456"),
    display_name="علی",
    registered_at=datetime(2026, 11, 13, tzinfo=UTC),
)


class InMemoryCustomers:
    def __init__(self, *customers: Customer) -> None:
        self._customers = customers
        self.calls: list[tuple[str, ChannelIdentity]] = []

    async def get_by_channel_identity(
        self, tenant_id: str, identity: ChannelIdentity
    ) -> Customer | None:
        self.calls.append((tenant_id, identity))
        return next(
            (c for c in self._customers if c.tenant_id == tenant_id and c.identity == identity),
            None,
        )


def test_returns_the_member_customer_of_the_tenant() -> None:
    repo = InMemoryCustomers(ALI)
    customer = asyncio.run(GetCustomerByChannel(repo).execute("rest_42", "bale", "98123456"))
    assert customer == ALI
    assert repo.calls == [("rest_42", ChannelIdentity("bale", "98123456"))]


def test_guest_raises_not_found() -> None:
    with pytest.raises(CustomerNotFoundError):
        asyncio.run(GetCustomerByChannel(InMemoryCustomers(ALI)).execute("rest_42", "bale", "1"))


def test_customer_of_another_tenant_is_not_found() -> None:
    with pytest.raises(CustomerNotFoundError):
        asyncio.run(
            GetCustomerByChannel(InMemoryCustomers(ALI)).execute("rest_77", "bale", "98123456")
        )


def test_invalid_channel_identity_is_rejected_before_any_lookup() -> None:
    repo = InMemoryCustomers(ALI)
    with pytest.raises(InvalidCustomerError):
        asyncio.run(GetCustomerByChannel(repo).execute("rest_42", "Bale", "98123456"))
    assert repo.calls == []
