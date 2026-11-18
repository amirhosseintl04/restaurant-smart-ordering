"""Use case `GetCustomerByChannel` with an in-memory repository (SAD 6.1, 8.2, 11.3)."""

import asyncio
from datetime import UTC, datetime

import pytest

from identity_service.application.get_customer_by_channel import GetCustomerByChannel
from identity_service.domain.customer import (
    ChannelIdentity,
    Customer,
    CustomerNotFoundError,
    IdentifiedCustomer,
    InvalidCustomerError,
)

ALI = Customer(
    customer_id="cus_9001",
    tenant_id="rest_42",
    display_name="علی",
    registered_at=datetime(2026, 11, 13, tzinfo=UTC),
)
ALI_BALE = ChannelIdentity("bale", "98123456")
ALI_WEB = ChannelIdentity("web", "w-ali-1")


class InMemoryCustomers:
    """Customers plus a (tenant, identity) -> customer_id map, like the two tables."""

    def __init__(self, *links: tuple[Customer, ChannelIdentity]) -> None:
        self._links = links
        self.calls: list[tuple[str, ChannelIdentity]] = []

    async def get_by_channel_identity(
        self, tenant_id: str, identity: ChannelIdentity
    ) -> Customer | None:
        self.calls.append((tenant_id, identity))
        return next(
            (c for c, i in self._links if c.tenant_id == tenant_id and i == identity),
            None,
        )


def test_returns_the_member_customer_with_the_looked_up_identity() -> None:
    repo = InMemoryCustomers((ALI, ALI_BALE))
    found = asyncio.run(GetCustomerByChannel(repo).execute("rest_42", "bale", "98123456"))
    assert found == IdentifiedCustomer(customer=ALI, identity=ALI_BALE)
    assert repo.calls == [("rest_42", ALI_BALE)]


def test_two_channel_identities_give_the_same_customer() -> None:
    use_case = GetCustomerByChannel(InMemoryCustomers((ALI, ALI_BALE), (ALI, ALI_WEB)))
    bale = asyncio.run(use_case.execute("rest_42", "bale", "98123456"))
    web = asyncio.run(use_case.execute("rest_42", "web", "w-ali-1"))
    assert bale.customer == web.customer == ALI
    assert (bale.identity, web.identity) == (ALI_BALE, ALI_WEB)


def test_guest_raises_not_found() -> None:
    with pytest.raises(CustomerNotFoundError):
        asyncio.run(
            GetCustomerByChannel(InMemoryCustomers((ALI, ALI_BALE))).execute("rest_42", "bale", "1")
        )


def test_customer_of_another_tenant_is_not_found() -> None:
    with pytest.raises(CustomerNotFoundError):
        asyncio.run(
            GetCustomerByChannel(InMemoryCustomers((ALI, ALI_BALE))).execute(
                "rest_77", "bale", "98123456"
            )
        )


def test_invalid_channel_identity_is_rejected_before_any_lookup() -> None:
    repo = InMemoryCustomers((ALI, ALI_BALE))
    with pytest.raises(InvalidCustomerError):
        asyncio.run(GetCustomerByChannel(repo).execute("rest_42", "Bale", "98123456"))
    assert repo.calls == []
