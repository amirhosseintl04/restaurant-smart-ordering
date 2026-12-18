"""Public chat endpoint (SAD 9.6, 11.2, 11.4; `contracts/openapi/conversation.yaml`).

`X-Tenant-Id` is checked by the platform middleware (400 `tenant-required` when missing) and
every query is scoped to that tenant (SAD 8.2).
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request

from conversation_service.api.schemas import (
    ChatMessageRequest,
    ChatOrder,
    ChatResponse,
    QuickReply,
    Suggestion,
)
from conversation_service.application.ports import InboundMessage, OrderUnavailableError
from conversation_service.application.use_cases import handle_message
from platform_lib.app import tenant_id as current_tenant_id
from platform_lib.problems import ProblemError, ProblemType

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

router = APIRouter(prefix="/v1/chat", tags=["public"])


def _documented_headers(
    x_tenant_id: Annotated[
        str,
        Header(
            alias="X-Tenant-Id",
            pattern=ID_PATTERN,
            description="Tenant of the request, set by the gateway from the API key (SAD 8.2).",
        ),
    ],
    x_correlation_id: Annotated[
        str | None,
        Header(
            alias="X-Correlation-Id",
            min_length=1,
            max_length=128,
            description="Correlation ID; generated when absent (SAD 11.1, 13.2).",
        ),
    ] = None,
) -> None:
    """Puts the contract headers into the OpenAPI document; the middleware enforces them."""


Tenant = Annotated[str, Depends(current_tenant_id)]


@router.post(
    "/messages",
    operation_id="post_chat_message",
    summary="Send a customer message or button action (channel adapter)",
    response_model=ChatResponse,
    dependencies=[Depends(_documented_headers)],
)
async def post_chat_message(
    body: ChatMessageRequest, tenant: Tenant, request: Request
) -> ChatResponse:
    message = InboundMessage(
        tenant_id=tenant,
        channel=body.channel,
        external_user_id=body.external_user_id,
        message_id=body.message_id,
        text=body.text,
        action_id=body.action_id,
        suggestion_id=body.suggestion_id,
    )
    try:
        result = await handle_message(
            message,
            request.app.state.store,
            request.app.state.pipeline,
            request.app.state.suggestions,
        )
    except OrderUnavailableError as exc:
        raise ProblemError(ProblemType.UPSTREAM_UNAVAILABLE, detail=str(exc)) from None
    return ChatResponse(
        session_id=result.session_id,
        reply=result.reply,
        order=ChatOrder.from_domain(result.order) if result.order else None,
        suggestion=(
            Suggestion(
                suggestion_id=offer.suggestion_id,
                type=offer.type.value,
                product_id=offer.product_id,
            )
            if (offer := result.suggestion)
            else None
        ),
        quick_replies=(
            [QuickReply(action_id=a, label=label) for a, label in offer.quick_replies]
            if offer
            else []
        ),
    )
