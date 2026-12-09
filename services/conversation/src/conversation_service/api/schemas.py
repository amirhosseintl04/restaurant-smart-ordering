"""Request and response schemas of `contracts/openapi/conversation.yaml`.

The request is one flat model instead of a pydantic union of `TextMessage` and
`ActionMessage`: it accepts and rejects exactly the bodies of the contract's `oneOf`, and its
validation errors point at the field (`body.text`) as the contract example shows, without the
union member's name in the pointer.
"""

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from conversation_service.domain.chat import PlacedOrder

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Money = Annotated[int, Field(ge=0)]
Channel = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
ExternalUserId = Annotated[str, Field(min_length=1, max_length=128)]
MessageId = Annotated[str, Field(min_length=1, max_length=128)]
ActionId = Literal["accept_suggestion", "decline_suggestion"]
OrderStatus = Literal["CREATED", "ACCEPTED", "PREPARING", "READY", "DELIVERED", "CANCELLED"]


class ChatMessageRequest(BaseModel):
    """Either a text message or a button action, never both (SAD 11.4)."""

    model_config = ConfigDict(extra="forbid")

    channel: Channel
    external_user_id: ExternalUserId
    message_id: MessageId
    text: Annotated[str, Field(min_length=1, max_length=500)] | None = None
    action_id: ActionId | None = None
    suggestion_id: Id | None = None

    @model_validator(mode="after")
    def _text_or_action(self) -> Self:
        is_text = self.text is not None and self.action_id is None and self.suggestion_id is None
        is_action = (
            self.text is None and self.action_id is not None and self.suggestion_id is not None
        )
        if not (is_text or is_action):
            raise ValueError("Send either text, or action_id with suggestion_id, but not both.")
        return self


class ChatOrderItem(BaseModel):
    product_id: Id
    name: Annotated[str, Field(min_length=1)]
    qty: Annotated[int, Field(ge=1)]
    unit_price: Money


class ChatOrder(BaseModel):
    order_id: Id
    status: OrderStatus
    items: list[ChatOrderItem]
    total: Money
    currency: Literal["IRT"]

    @classmethod
    def from_domain(cls, order: PlacedOrder) -> "ChatOrder":
        return cls.model_validate(
            {
                "order_id": order.order_id,
                "status": order.status,
                "items": [
                    {
                        "product_id": item.product_id,
                        "name": item.name,
                        "qty": item.qty,
                        "unit_price": item.unit_price,
                    }
                    for item in order.items
                ],
                "total": order.total,
                "currency": order.currency,
            }
        )


class Suggestion(BaseModel):
    suggestion_id: Id
    type: Literal["complement", "promotion"]
    product_id: Id


class QuickReply(BaseModel):
    action_id: ActionId
    label: Annotated[str, Field(min_length=1, max_length=64)]


class ChatResponse(BaseModel):
    """SAD 9.6: all five fields are always present."""

    session_id: Id
    reply: Annotated[str, Field(min_length=1)]
    order: ChatOrder | None
    suggestion: Suggestion | None
    quick_replies: list[QuickReply]
