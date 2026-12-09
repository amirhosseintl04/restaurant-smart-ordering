"""SQL implementation of `SuggestionStore`; every query filters by `tenant_id` (SAD 8.2).

State changes and their outbox row commit in one transaction (SAD 6.3, ADR-10).
"""

from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conversation_service.application.suggestions import OrderSuggestionHistory, StoredSuggestion
from conversation_service.domain.suggestions import SuggestionStatus, SuggestionType
from conversation_service.infrastructure.models import Outbox
from conversation_service.infrastructure.suggestion_models import SuggestionRow
from platform_lib.envelope import EventEnvelope
from platform_lib.outbox import add_to_outbox


def _stored(row: SuggestionRow) -> StoredSuggestion:
    return StoredSuggestion(
        suggestion_id=row.suggestion_id,
        session_id=row.session_id,
        order_id=row.order_id,
        product_id=row.product_id,
        type=SuggestionType(row.type),
        status=SuggestionStatus(row.status),
    )


class SqlSuggestionStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def history(
        self, tenant_id: str, session_id: str, order_id: str
    ) -> OrderSuggestionHistory:
        async with self._sessions() as db, db.begin():
            rows = (
                await db.scalars(
                    select(SuggestionRow)
                    .where(
                        SuggestionRow.tenant_id == tenant_id,
                        SuggestionRow.session_id == session_id,
                    )
                    .order_by(SuggestionRow.created_at, SuggestionRow.suggestion_id)
                )
            ).all()
        declined = frozenset(
            r.product_id for r in rows if r.status == SuggestionStatus.DECLINED.value
        )
        for_order = [r for r in rows if r.order_id == order_id]
        open_row = next((r for r in for_order if r.status == SuggestionStatus.SHOWN.value), None)
        return OrderSuggestionHistory(
            declined_product_ids=declined,
            suggested_product_ids=frozenset(r.product_id for r in for_order),
            open_suggestion=_stored(open_row) if open_row else None,
        )

    async def save_shown(
        self, tenant_id: str, suggestion: StoredSuggestion, event: EventEnvelope
    ) -> None:
        async with self._sessions() as db, db.begin():
            db.add(
                SuggestionRow(
                    tenant_id=tenant_id,
                    suggestion_id=suggestion.suggestion_id,
                    session_id=suggestion.session_id,
                    order_id=suggestion.order_id,
                    product_id=suggestion.product_id,
                    type=suggestion.type.value,
                    status=SuggestionStatus.SHOWN.value,
                )
            )
            add_to_outbox(db, Outbox, event)

    async def get(self, tenant_id: str, suggestion_id: str) -> StoredSuggestion | None:
        async with self._sessions() as db, db.begin():
            row = await db.scalar(
                select(SuggestionRow).where(
                    SuggestionRow.tenant_id == tenant_id,
                    SuggestionRow.suggestion_id == suggestion_id,
                )
            )
        return _stored(row) if row else None

    async def resolve(
        self,
        tenant_id: str,
        suggestion_id: str,
        status: SuggestionStatus,
        event: EventEnvelope,
    ) -> bool:
        async with self._sessions() as db, db.begin():
            result = await db.execute(
                update(SuggestionRow)
                .where(
                    SuggestionRow.tenant_id == tenant_id,
                    SuggestionRow.suggestion_id == suggestion_id,
                    SuggestionRow.status == SuggestionStatus.SHOWN.value,
                )
                .values(status=status.value, resolved_at=datetime.now(UTC))
            )
            if result.rowcount != 1:
                return False
            add_to_outbox(db, Outbox, event)
            return True
