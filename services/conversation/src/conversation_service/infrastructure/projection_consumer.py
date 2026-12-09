"""Wiring of the Catalog event handlers and the snapshot rebuild runner (SAD 6.3, 7.3, 8.3).

`projection_event_handlers` is the handler map for the platform consumer supervisor of
`conversation.q` (binding `catalog.*`). Each handler runs inside `process_once`, so the
projection change and the `processed_events` row commit together; a failure (for example the
embedding provider being down) propagates to the platform retry path (F1-17).

`RebuildOnStart` is a background component that rebuilds the configured tenants from Catalog's
snapshot after start-up without blocking readiness; failures are logged and retried with a
doubling backoff.
"""

import asyncio
import contextlib

from sqlalchemy.ext.asyncio import AsyncSession

from conversation_service.application.llm_ports import EmbeddingProvider
from conversation_service.application.projection import (
    HANDLED_EVENT_TYPES,
    ProjectionUnitOfWork,
    SnapshotSource,
    apply_event,
    rebuild_projection,
)
from conversation_service.infrastructure.projection_repository import SqlProjectionRepository
from platform_lib.envelope import EventEnvelope
from platform_lib.logs import get_logger
from platform_lib.outbox import EventHandler

logger = get_logger(__name__)

INITIAL_BACKOFF_S = 2.0
MAX_BACKOFF_S = 60.0


def projection_event_handlers(embedder: EmbeddingProvider) -> dict[str, EventHandler]:
    async def handle(session: AsyncSession, envelope: EventEnvelope) -> None:
        await apply_event(SqlProjectionRepository(session), embedder, envelope)

    return dict.fromkeys(HANDLED_EVENT_TYPES, handle)


class RebuildOnStart:
    """Rebuilds `tenants` once in the background; implements `BackgroundComponent`."""

    def __init__(
        self,
        tenants: list[str],
        source: SnapshotSource,
        unit_of_work: ProjectionUnitOfWork,
        embedder: EmbeddingProvider,
        *,
        initial_backoff_s: float = INITIAL_BACKOFF_S,
        max_backoff_s: float = MAX_BACKOFF_S,
    ) -> None:
        self._tenants = tenants
        self._source = source
        self._unit_of_work = unit_of_work
        self._embedder = embedder
        self._initial_backoff_s = initial_backoff_s
        self._max_backoff_s = max_backoff_s
        self._task: asyncio.Task[None] | None = None

    def start(self) -> None:
        if self._tenants and self._task is None:
            self._task = asyncio.create_task(self._run(), name="menu-projection-rebuild")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def wait(self) -> None:
        """Wait until every tenant was rebuilt (tests)."""
        if self._task is not None:
            await self._task

    async def _run(self) -> None:
        for tenant_id in self._tenants:
            backoff = self._initial_backoff_s
            while True:
                try:
                    await rebuild_projection(
                        tenant_id, self._source, self._unit_of_work, self._embedder
                    )
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001 - retried with backoff, never fatal
                    logger.warning(
                        "projection_rebuild_failed",
                        tenant_id=tenant_id,
                        error=f"{type(exc).__name__}: {exc}",
                        retry_in_s=backoff,
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, self._max_backoff_s)
