"""Request context middleware: correlation ID, tenant ID and the last-resort 500 (SAD 8.2, 13.2).

- `X-Correlation-Id` is read from the request (gateway or internal caller) or generated, bound
  to the logs and to `request.state.correlation_id`, and echoed on every response.
- `X-Tenant-Id` is required on `/v1/*` and `/internal/*`. Services sit on the internal network
  only, so on public paths the value can only come from Kong, which strips any client-supplied
  value (SAD 8.2 points 2 and 3); internal callers propagate it (`platform_lib.http_client`).
  A missing or blank value answers `400 tenant-required`, a malformed one
  `422 validation-error`. The value is bound to the logs and to `request.state.tenant_id`.
- An unexpected exception becomes `500 internal-error` here, inside the correlation scope, so
  the response still carries the header and the log line the IDs.

It is a pure ASGI middleware, not `BaseHTTPMiddleware`, so the context variables it sets are
visible to the endpoint and to background work started from it.
"""

import re
from collections.abc import Sequence

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from platform_lib.context import (
    CORRELATION_ID_HEADER,
    TENANT_ID_HEADER,
    bound_context,
    new_correlation_id,
)
from platform_lib.logs import get_logger
from platform_lib.problems import ProblemType, internal_error_response, problem_response

DEFAULT_TENANT_PREFIXES = ("/v1", "/internal")
TENANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")  # common.schema.json#/$defs/id
MAX_CORRELATION_ID_LENGTH = 128

logger = get_logger(__name__)


def _path_requires_tenant(path: str, prefixes: Sequence[str]) -> bool:
    return any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)


def _valid_correlation_id(value: str | None) -> bool:
    return bool(value) and len(value) <= MAX_CORRELATION_ID_LENGTH and value.isprintable()  # type: ignore[arg-type]


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, tenant_prefixes: Sequence[str] = DEFAULT_TENANT_PREFIXES):
        self.app = app
        self.tenant_prefixes = tuple(tenant_prefixes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        incoming = headers.get(CORRELATION_ID_HEADER)
        correlation_id = incoming if _valid_correlation_id(incoming) else new_correlation_id()
        state = scope.setdefault("state", {})
        state["correlation_id"] = correlation_id
        path = scope["path"]
        response_started = False

        async def send_with_correlation(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                MutableHeaders(scope=message)[CORRELATION_ID_HEADER] = correlation_id
            await send(message)

        with bound_context(correlation_id=correlation_id):
            tenant_id = (headers.get(TENANT_ID_HEADER) or "").strip()
            if _path_requires_tenant(path, self.tenant_prefixes):
                if not tenant_id:
                    response = problem_response(
                        ProblemType.TENANT_REQUIRED,
                        instance=path,
                        detail="The X-Tenant-Id header is missing.",
                    )
                    await response(scope, receive, send_with_correlation)
                    return
                if not TENANT_ID_PATTERN.match(tenant_id):
                    response = problem_response(
                        ProblemType.VALIDATION_ERROR,
                        instance=path,
                        detail="The request is not valid.",
                        extensions={
                            "errors": [
                                {
                                    "pointer": "header.x-tenant-id",
                                    "detail": "String should match pattern "
                                    f"'{TENANT_ID_PATTERN.pattern}'",
                                }
                            ]
                        },
                    )
                    await response(scope, receive, send_with_correlation)
                    return
                state["tenant_id"] = tenant_id
            else:
                # Health checks and other infrastructure paths carry no tenant.
                tenant_id = ""

            with bound_context(tenant_id=tenant_id or None):
                try:
                    await self.app(scope, receive, send_with_correlation)
                except Exception:
                    logger.exception("unhandled_exception", path=path, method=scope["method"])
                    if response_started:
                        raise
                    await internal_error_response(path)(scope, receive, send_with_correlation)
