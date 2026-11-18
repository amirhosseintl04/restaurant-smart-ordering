"""Port for loading customers; implemented in `infrastructure` (SAD 12.4)."""

from typing import Protocol

from identity_service.domain.customer import ChannelIdentity, Customer


class CustomerRepository(Protocol):
    async def get_by_channel_identity(
        self, tenant_id: str, identity: ChannelIdentity
    ) -> Customer | None:
        """The customer of `tenant_id` owning this channel identity, or None for a guest."""
        ...
