"""SQL unit of work: one session and transaction, the stores and the outbox (SAD 6.3, ADR-10)."""

from types import TracebackType
from typing import Self

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from order_service.application.ports import ConcurrentWriteError
from order_service.infrastructure.models import Outbox
from order_service.infrastructure.repository import (
    SqlIdempotencyStore,
    SqlOrderStore,
    SqlTenantStatusStore,
)
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import add_to_outbox


class SqlUnitOfWork:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._session: AsyncSession | None = None

    @property
    def session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("unit of work used outside `async with`")
        return self._session

    async def __aenter__(self) -> Self:
        self._session = self._sessions()
        self.orders = SqlOrderStore(self._session)
        self.keys = SqlIdempotencyStore(self._session)
        self.tenants = SqlTenantStatusStore(self._session)
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        session, self._session = self.session, None
        try:
            await session.rollback()
        finally:
            await session.close()

    def publish(self, envelope: EventEnvelope) -> None:
        add_to_outbox(self.session, Outbox, envelope)

    async def commit(self) -> None:
        try:
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise ConcurrentWriteError(str(exc.orig)) from exc
