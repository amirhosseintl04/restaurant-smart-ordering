"""Tables of `conversation_db` (SAD 8.1). Every tenant-data table has `tenant_id` (SAD 8.2).

Iteration 1 creates `sessions`, `messages`, `outbox` and `processed_events`; `menu_projection`
(SAD 8.3) and `suggestions` arrive with their iterations. Keys are composite
`(tenant_id, <id>)` and the foreign key carries `tenant_id`, so a message can never point at
another tenant's session.
"""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.outbox import OutboxMixin, ProcessedEventMixin

ID_LENGTH = 64
CHANNEL_LENGTH = 32
EXTERNAL_ID_LENGTH = 128


class Base(DeclarativeBase):
    pass


class SessionRow(Base):
    """One conversation per tenant, channel and channel user (SAD 9.1)."""

    __tablename__ = "sessions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "channel", "external_user_id", name="uq_sessions_channel_user"
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    channel: Mapped[str] = mapped_column(String(CHANNEL_LENGTH))
    external_user_id: Mapped[str] = mapped_column(String(EXTERNAL_ID_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_message_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class MessageRow(Base):
    """A customer message (`in`) or the reply to it (`out`).

    `channel_message_id` is the channel's `message_id`; for a reply it is the message being
    answered. The unique key stores each one once per direction, so a resent message is not
    recorded twice.
    """

    __tablename__ = "messages"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["sessions.tenant_id", "sessions.session_id"],
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id",
            "session_id",
            "direction",
            "channel_message_id",
            name="uq_messages_channel_message",
        ),
        CheckConstraint("direction IN ('in', 'out')", name="ck_messages_direction"),
        Index("ix_messages_session_created", "tenant_id", "session_id", "created_at"),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    message_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(ID_LENGTH))
    direction: Mapped[str] = mapped_column(String(3))
    channel_message_id: Mapped[str] = mapped_column(String(EXTERNAL_ID_LENGTH))
    text: Mapped[str | None] = mapped_column(Text)
    action_id: Mapped[str | None] = mapped_column(String(ID_LENGTH))
    suggestion_id: Mapped[str | None] = mapped_column(String(ID_LENGTH))
    order_id: Mapped[str | None] = mapped_column(String(ID_LENGTH))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Outbox(OutboxMixin, Base):
    """Conversation publishes suggestion events from Iteration 2 (SAD 6.3, 7.2, ADR-10)."""


class ProcessedEvent(ProcessedEventMixin, Base):
    """Conversation consumes `catalog.*` for its menu read model (SAD 7.3, 8.3) later."""
