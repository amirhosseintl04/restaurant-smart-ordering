"""SQLAlchemy implementation of `CustomerRepository`; every query filters by tenant (SAD 8.2)."""

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from identity_service.domain.customer import ChannelIdentity, Customer
from identity_service.infrastructure.models import ChannelIdentityRow, CustomerRow


def _aware(value: datetime) -> datetime:
    # PostgreSQL returns timestamptz values aware; SQLite (tests) drops the zone.
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def to_domain(row: CustomerRow) -> Customer:
    return Customer(
        customer_id=row.customer_id,
        tenant_id=row.tenant_id,
        display_name=row.display_name,
        registered_at=_aware(row.registered_at),
    )


class SqlCustomerRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_by_channel_identity(
        self, tenant_id: str, identity: ChannelIdentity
    ) -> Customer | None:
        # Join on both key columns so an identity can only reach a customer of its own tenant.
        row = await self._session.scalar(
            select(CustomerRow)
            .join(
                ChannelIdentityRow,
                (ChannelIdentityRow.tenant_id == CustomerRow.tenant_id)
                & (ChannelIdentityRow.customer_id == CustomerRow.customer_id),
            )
            .where(
                CustomerRow.tenant_id == tenant_id,
                ChannelIdentityRow.tenant_id == tenant_id,
                ChannelIdentityRow.channel == identity.channel,
                ChannelIdentityRow.external_user_id == identity.external_user_id,
            )
        )
        return None if row is None else to_domain(row)
