"""Liveness and readiness endpoints (SAD 13.2; `HealthLive`, `HealthReady` in the contracts).

`/health/live` answers `200 {"status": "ok"}` while the process runs. `/health/ready` runs the
readiness checks and answers `200` when all pass or `503` otherwise, both with
`{"status": "ok" | "unavailable", "checks": {"database": "ok" | "failed", "broker": ...}}`.
A check is a callable returning a bool, or an awaitable of one; an exception, `False` or a
timeout counts as failed.
"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Mapping
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from platform_lib.logs import get_logger

ReadinessCheck = Callable[[], bool | Awaitable[bool]]
REQUIRED_CHECKS = ("database", "broker")
DEFAULT_CHECK_TIMEOUT_S = 2.0

logger = get_logger(__name__)


class HealthLive(BaseModel):
    status: Literal["ok"] = "ok"


class HealthReady(BaseModel):
    status: Literal["ok", "unavailable"]
    checks: dict[str, Literal["ok", "failed"]]


async def _run_check(name: str, check: ReadinessCheck, timeout_s: float) -> bool:
    try:
        async with asyncio.timeout(timeout_s):
            result = check()
            if inspect.isawaitable(result):
                result = await result
        if result is not True:
            logger.warning("readiness_check_failed", check=name)
        return result is True
    except Exception as exc:  # a failing dependency must not break the probe itself
        logger.warning("readiness_check_failed", check=name, error=type(exc).__name__)
        return False


async def readiness(
    checks: Mapping[str, ReadinessCheck], timeout_s: float = DEFAULT_CHECK_TIMEOUT_S
) -> HealthReady:
    names = list(checks)
    results = await asyncio.gather(*(_run_check(n, checks[n], timeout_s) for n in names))
    report = {name: ("ok" if ok else "failed") for name, ok in zip(names, results, strict=True)}
    return HealthReady(status="ok" if all(results) else "unavailable", checks=report)


def health_router(
    checks: Mapping[str, ReadinessCheck], timeout_s: float = DEFAULT_CHECK_TIMEOUT_S
) -> APIRouter:
    missing = [name for name in REQUIRED_CHECKS if name not in checks]
    if missing:
        raise ValueError(f"readiness checks required by the contract are missing: {missing}")
    frozen = dict(checks)
    router = APIRouter(prefix="/health", tags=["health"])

    @router.get("/live", operation_id="health_live", response_model=HealthLive)
    async def live() -> HealthLive:
        return HealthLive()

    @router.get(
        "/ready",
        operation_id="health_ready",
        response_model=HealthReady,
        responses={503: {"model": HealthReady, "description": "A dependency is unreachable."}},
    )
    async def ready() -> JSONResponse:
        report = await readiness(frozen, timeout_s)
        return JSONResponse(report.model_dump(), status_code=200 if report.status == "ok" else 503)

    return router
