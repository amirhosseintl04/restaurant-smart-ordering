"""CLI: rebuild a tenant's menu projection from Catalog's snapshot (SAD 8.3, ADR-08).

    python -m conversation_service.rebuild_projection --tenant rest_42

Reads `DATABASE_URL`, `CATALOG_BASE_URL`, `LLM_PROVIDER`, `EMBEDDING_DIM` and the other
embedding settings from the environment. Safe to repeat; exits 1 when Catalog or the
embedding provider fails.
"""

import argparse
import asyncio
import sys

from conversation_service.api.settings import ConversationSettings, get_conversation_settings
from conversation_service.application.projection import RebuildResult, rebuild_projection
from conversation_service.infrastructure.catalog_client import (
    HttpCatalogSnapshot,
    build_catalog_client,
)
from conversation_service.infrastructure.llm.factory import build_embedding_provider
from conversation_service.infrastructure.projection_repository import sql_unit_of_work
from platform_lib.context import bound_context, new_correlation_id
from platform_lib.db import create_worker_engine, session_factory


async def run(settings: ConversationSettings, tenant_id: str) -> RebuildResult:
    engine = create_worker_engine(settings)
    client = build_catalog_client(settings.catalog_base_url)
    try:
        with bound_context(correlation_id=new_correlation_id(), tenant_id=tenant_id):
            return await rebuild_projection(
                tenant_id,
                HttpCatalogSnapshot(client),
                sql_unit_of_work(session_factory(engine)),
                build_embedding_provider(settings),
            )
    finally:
        await client.aclose()
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tenant", required=True, help="tenant (restaurant) ID, e.g. rest_42")
    args = parser.parse_args(argv)
    result = asyncio.run(run(get_conversation_settings(), args.tenant))
    print(
        f"tenant={result.tenant_id} upserted={result.upserted} "
        f"embedded={result.embedded} removed={result.removed}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
