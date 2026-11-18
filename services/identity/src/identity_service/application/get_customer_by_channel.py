"""Use case: member-customer lookup by channel identity (SAD 6.1, 11.3).

Conversation calls it once per session; a guest is a normal outcome and raises
`CustomerNotFoundError`, which the API maps to `404 not-found`.
"""

from identity_service.domain.customer import (
    ChannelIdentity,
    CustomerNotFoundError,
    IdentifiedCustomer,
)
from identity_service.domain.repository import CustomerRepository


class GetCustomerByChannel:
    def __init__(self, customers: CustomerRepository) -> None:
        self._customers = customers

    async def execute(
        self, tenant_id: str, channel: str, external_user_id: str
    ) -> IdentifiedCustomer:
        identity = ChannelIdentity(channel=channel, external_user_id=external_user_id)
        customer = await self._customers.get_by_channel_identity(tenant_id, identity)
        if customer is None:
            raise CustomerNotFoundError
        return IdentifiedCustomer(customer=customer, identity=identity)
