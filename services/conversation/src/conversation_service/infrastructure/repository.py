"""SQL implementation of `ConversationStore`; every query filters by `tenant_id` (SAD 8.2)."""

import uuid
from collections.abc import Callable

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conversation_service.application.ports import InboundMessage
from conversation_service.infrastructure.models import MessageRow, SessionRow

IdFactory = Callable[[str], str]


def new_id(prefix: str) -> str:
    """Opaque, URL-safe ID such as `s_3f9c...` (contract `Id`)."""
    return f"{prefix}_{uuid.uuid4().hex}"


class SqlConversationStore:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], id_factory: IdFactory = new_id
    ) -> None:
        self._sessions = sessions
        self._new_id = id_factory

    async def _find_session(
        self, db: AsyncSession, tenant_id: str, channel: str, external_user_id: str
    ) -> str | None:
        return await db.scalar(
            select(SessionRow.session_id).where(
                SessionRow.tenant_id == tenant_id,
                SessionRow.channel == channel,
                SessionRow.external_user_id == external_user_id,
            )
        )

    async def _session_id(self, tenant_id: str, channel: str, external_user_id: str) -> str:
        async with self._sessions() as db:
            async with db.begin():
                found = await self._find_session(db, tenant_id, channel, external_user_id)
            if found is not None:
                return found
            try:
                async with db.begin():
                    session_id = self._new_id("s")
                    db.add(
                        SessionRow(
                            tenant_id=tenant_id,
                            session_id=session_id,
                            channel=channel,
                            external_user_id=external_user_id,
                        )
                    )
                return session_id
            except IntegrityError:
                # A concurrent first message of the same user created the session.
                async with db.begin():
                    found = await self._find_session(db, tenant_id, channel, external_user_id)
                if found is None:
                    raise
                return found

    async def _insert_once(self, row: MessageRow) -> None:
        async with self._sessions() as db:
            try:
                async with db.begin():
                    exists = await db.scalar(
                        select(MessageRow.message_id).where(
                            MessageRow.tenant_id == row.tenant_id,
                            MessageRow.session_id == row.session_id,
                            MessageRow.direction == row.direction,
                            MessageRow.channel_message_id == row.channel_message_id,
                        )
                    )
                    if exists is not None:
                        return
                    db.add(row)
                    await db.execute(
                        update(SessionRow)
                        .where(
                            SessionRow.tenant_id == row.tenant_id,
                            SessionRow.session_id == row.session_id,
                        )
                        .values(last_message_at=func.now())
                    )
            except IntegrityError:
                return  # stored by a concurrent duplicate request

    async def record_inbound(self, message: InboundMessage) -> str:
        session_id = await self._session_id(
            message.tenant_id, message.channel, message.external_user_id
        )
        await self._insert_once(
            MessageRow(
                tenant_id=message.tenant_id,
                message_id=self._new_id("m"),
                session_id=session_id,
                direction="in",
                channel_message_id=message.message_id,
                text=message.text,
                action_id=message.action_id,
                suggestion_id=message.suggestion_id,
            )
        )
        return session_id

    async def latest_order_id(self, tenant_id: str, session_id: str) -> str | None:
        """The order of the newest reply of the session that carried one."""
        async with self._sessions() as db:
            return await db.scalar(
                select(MessageRow.order_id)
                .where(
                    MessageRow.tenant_id == tenant_id,
                    MessageRow.session_id == session_id,
                    MessageRow.direction == "out",
                    MessageRow.order_id.is_not(None),
                )
                .order_by(MessageRow.created_at.desc(), MessageRow.message_id.desc())
                .limit(1)
            )

    async def record_reply(
        self,
        *,
        tenant_id: str,
        session_id: str,
        reply_to: str,
        text: str,
        order_id: str | None,
    ) -> None:
        await self._insert_once(
            MessageRow(
                tenant_id=tenant_id,
                message_id=self._new_id("m"),
                session_id=session_id,
                direction="out",
                channel_message_id=reply_to,
                text=text,
                order_id=order_id,
            )
        )
