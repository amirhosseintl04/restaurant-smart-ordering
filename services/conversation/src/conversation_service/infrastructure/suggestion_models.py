"""`suggestions` table of `conversation_db` (SAD 8.1, 8.2, 9.4); `tenant_id` on every row."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from conversation_service.infrastructure.models import ID_LENGTH, Base


class SuggestionRow(Base):
    """One suggestion shown for an order: `shown`, then `accepted` or `declined`."""

    __tablename__ = "suggestions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["sessions.tenant_id", "sessions.session_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("type IN ('complement', 'promotion')", name="ck_suggestions_type"),
        CheckConstraint(
            "status IN ('shown', 'accepted', 'declined')", name="ck_suggestions_status"
        ),
        Index("ix_suggestions_order", "tenant_id", "order_id"),
        Index("ix_suggestions_session", "tenant_id", "session_id"),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    suggestion_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(ID_LENGTH))
    order_id: Mapped[str] = mapped_column(String(ID_LENGTH))
    product_id: Mapped[str] = mapped_column(String(ID_LENGTH))
    type: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), default="shown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)
