"""FastAPI app factory shared by every service (SAD 11.1, 13.2).

`create_app` wires the parts every service needs and nothing domain-specific: JSON logging,
the request context middleware, RFC 9457 error handlers and the health endpoints. Services add
their own routers and lifespan.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from platform_lib.health import DEFAULT_CHECK_TIMEOUT_S, ReadinessCheck, health_router
from platform_lib.logs import configure_logging
from platform_lib.middleware import DEFAULT_TENANT_PREFIXES, RequestContextMiddleware
from platform_lib.problems import (
    ProblemError,
    handle_http_exception,
    handle_problem_error,
    handle_validation_error,
)
from platform_lib.settings import ServiceSettings


def create_app(
    settings: ServiceSettings,
    *,
    readiness_checks: Mapping[str, ReadinessCheck],
    title: str | None = None,
    version: str = "0.1.0",
    lifespan: Any = None,
    tenant_prefixes: Sequence[str] = DEFAULT_TENANT_PREFIXES,
    check_timeout_s: float = DEFAULT_CHECK_TIMEOUT_S,
    configure_logs: bool = True,
) -> FastAPI:
    """Build the service app.

    `readiness_checks` must contain `database` and `broker` (the `HealthReady` contract), see
    `platform_lib.db.database_check` and `platform_lib.topology.broker_check`.
    """
    if configure_logs:
        configure_logging(settings.service_name, settings.log_level)
    app = FastAPI(title=title or settings.service_name, version=version, lifespan=lifespan)
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware, tenant_prefixes=tenant_prefixes)
    app.add_exception_handler(ProblemError, handle_problem_error)
    app.add_exception_handler(RequestValidationError, handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, handle_http_exception)
    app.include_router(health_router(readiness_checks, check_timeout_s))
    return app


# FastAPI dependencies --------------------------------------------------------------------


def tenant_id(request: Request) -> str:
    """The tenant of the current `/v1` or `/internal` request, checked by the middleware."""
    value = getattr(request.state, "tenant_id", None)
    if not value:
        # Only reachable on a path outside the tenant prefixes; a programming error.
        raise RuntimeError("tenant_id dependency used on a path without X-Tenant-Id")
    return value


def correlation_id(request: Request) -> str:
    return request.state.correlation_id
