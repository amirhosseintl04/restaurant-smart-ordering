"""Internal routes (SAD 11.3); reachable on the internal network only, never via Kong."""

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from identity_service.api.schemas import CHANNEL_PATTERN, ID_PATTERN, CustomerOut, problem_response
from identity_service.application.get_customer_by_channel import GetCustomerByChannel
from identity_service.domain.customer import CustomerNotFoundError
from identity_service.infrastructure.repository import SqlCustomerRepository
from platform_lib.app import tenant_id
from platform_lib.problems import ProblemError, ProblemType


def internal_headers(
    x_tenant_id: Annotated[str, Header(alias="X-Tenant-Id", pattern=ID_PATTERN)],
    x_correlation_id: Annotated[
        str | None, Header(alias="X-Correlation-Id", min_length=1, max_length=128)
    ] = None,
) -> None:
    """Documents the headers of `identity.yaml`; `RequestContextMiddleware` enforces them."""


async def session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessions() as db_session:
        yield db_session


def get_customer_by_channel_use_case(
    db_session: Annotated[AsyncSession, Depends(session)],
) -> GetCustomerByChannel:
    return GetCustomerByChannel(SqlCustomerRepository(db_session))


router = APIRouter(prefix="/internal", tags=["internal"], dependencies=[Depends(internal_headers)])


@router.get(
    "/customers/by-channel",
    operation_id="get_customer_by_channel",
    summary="Member-customer profile by channel identity (Conversation → Identity)",
    response_model=CustomerOut,
    responses={
        400: problem_response("`tenant-required`: the `X-Tenant-Id` header is missing or blank."),
        404: problem_response("`not-found`: no member customer with this channel identity."),
        422: problem_response("`validation-error`: a header or query parameter is invalid."),
        "default": problem_response("`internal-error` or any other problem."),
    },
)
async def get_customer_by_channel(
    tenant: Annotated[str, Depends(tenant_id)],
    use_case: Annotated[GetCustomerByChannel, Depends(get_customer_by_channel_use_case)],
    channel: Annotated[str, Query(pattern=CHANNEL_PATTERN)],
    external_user_id: Annotated[str, Query(min_length=1, max_length=128)],
) -> CustomerOut:
    try:
        customer = await use_case.execute(tenant, channel, external_user_id)
    except CustomerNotFoundError:
        raise ProblemError(
            ProblemType.NOT_FOUND, detail="No member customer for this channel identity."
        ) from None
    return CustomerOut.from_domain(customer)
