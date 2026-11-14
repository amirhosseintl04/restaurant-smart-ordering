"""RFC 9457 problem details (SAD 11.1, 11.5; `contracts/openapi/README.md`, "Problem types").

Services raise `ProblemError(ProblemType.X, detail=..., **extensions)`; the handlers installed
by `platform_lib.app.create_app` turn it into an `application/problem+json` response with
`type`, `title`, `status`, `detail`, `instance`, `correlation_id` and the extension members.
"""

from collections.abc import Mapping, Sequence
from enum import Enum
from http import HTTPStatus
from typing import Any

from fastapi import Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from platform_lib.context import current_correlation_id

PROBLEM_BASE_URI = "https://api.example.com/problems/"
PROBLEM_MEDIA_TYPE = "application/problem+json"
RESERVED_MEMBERS = frozenset({"type", "title", "status", "detail", "instance", "correlation_id"})


class ProblemType(Enum):
    """The problem types of the API contracts: (slug, HTTP status, title)."""

    TENANT_REQUIRED = ("tenant-required", 400, "Tenant required")
    VALIDATION_ERROR = ("validation-error", 422, "Validation error")
    NOT_FOUND = ("not-found", 404, "Not found")
    ITEM_UNAVAILABLE = ("item-unavailable", 409, "Item unavailable")
    UNKNOWN_ITEM = ("unknown-item", 422, "Unknown item")
    ORDER_NOT_EDITABLE = ("order-not-editable", 409, "Order not editable")
    ITEM_NOT_IN_ORDER = ("item-not-in-order", 422, "Item not in order")
    EMPTY_ORDER = ("empty-order", 422, "Empty order")
    IDEMPOTENCY_KEY_REUSED = ("idempotency-key-reused", 422, "Idempotency key reused")
    RESTAURANT_SUSPENDED = ("restaurant-suspended", 403, "Restaurant suspended")
    UPSTREAM_UNAVAILABLE = ("upstream-unavailable", 503, "Upstream unavailable")
    INTERNAL_ERROR = ("internal-error", 500, "Internal error")

    def __init__(self, slug: str, status: int, title: str) -> None:
        self.slug = slug
        self.status = status
        self.title = title

    @property
    def uri(self) -> str:
        return PROBLEM_BASE_URI + self.slug


class ProblemError(Exception):
    """Raise to answer with a problem type; `extensions` become extra members of the body."""

    def __init__(self, problem: ProblemType, detail: str | None = None, **extensions: Any) -> None:
        clash = RESERVED_MEMBERS.intersection(extensions)
        if clash:
            raise ValueError(f"extension members clash with RFC 9457 members: {sorted(clash)}")
        super().__init__(detail or problem.title)
        self.problem = problem
        self.detail = detail
        self.extensions = extensions


def problem_body(
    *,
    type_uri: str,
    title: str,
    status: int,
    detail: str | None = None,
    instance: str | None = None,
    correlation_id: str | None = None,
    extensions: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"type": type_uri, "title": title, "status": status}
    if detail is not None:
        body["detail"] = detail
    if instance is not None:
        body["instance"] = instance
    body["correlation_id"] = correlation_id or current_correlation_id() or ""
    body.update(jsonable_encoder(dict(extensions or {})))
    return body


def problem_response(
    problem: ProblemType,
    *,
    instance: str | None,
    detail: str | None = None,
    extensions: Mapping[str, Any] | None = None,
    correlation_id: str | None = None,
) -> JSONResponse:
    body = problem_body(
        type_uri=problem.uri,
        title=problem.title,
        status=problem.status,
        detail=detail,
        instance=instance,
        correlation_id=correlation_id,
        extensions=extensions,
    )
    return _json(body)


def _json(body: dict[str, Any]) -> JSONResponse:
    # The X-Correlation-Id response header is set by RequestContextMiddleware for every
    # response, so it is not repeated here.
    return JSONResponse(body, status_code=body["status"], media_type=PROBLEM_MEDIA_TYPE)


def validation_errors(errors: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Pydantic errors as `{pointer, detail}`, pointer like `body.items.0.qty` (contracts)."""
    return [
        {"pointer": ".".join(str(part) for part in error.get("loc", ())), "detail": error["msg"]}
        for error in errors
    ]


# Exception handlers ----------------------------------------------------------------------


async def handle_problem_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProblemError)
    return problem_response(
        exc.problem, instance=request.url.path, detail=exc.detail, extensions=exc.extensions
    )


async def handle_validation_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)
    return problem_response(
        ProblemType.VALIDATION_ERROR,
        instance=request.url.path,
        detail="The request is not valid.",
        extensions={"errors": validation_errors(exc.errors())},
    )


_STATUS_PROBLEMS = {problem.status: problem for problem in (ProblemType.NOT_FOUND,)}


async def handle_http_exception(request: Request, exc: Exception) -> JSONResponse:
    """Framework HTTP errors (unknown route, wrong method) as problem+json."""
    assert isinstance(exc, StarletteHTTPException)
    known = _STATUS_PROBLEMS.get(exc.status_code)
    if known is not None:
        response = problem_response(known, instance=request.url.path, detail=str(exc.detail))
    else:
        phrase = HTTPStatus(exc.status_code).phrase
        body = problem_body(
            type_uri=PROBLEM_BASE_URI + phrase.lower().replace(" ", "-"),
            title=phrase,
            status=exc.status_code,
            detail=str(exc.detail),
            instance=request.url.path,
        )
        response = _json(body)
    if exc.headers:
        response.headers.update(exc.headers)
    return response


def internal_error_response(instance: str | None) -> JSONResponse:
    """The 500 body; never carries exception text or a traceback (SAD 13.1)."""
    return problem_response(
        ProblemType.INTERNAL_ERROR,
        instance=instance,
        detail="An unexpected error occurred. Quote the correlation_id when reporting it.",
    )
