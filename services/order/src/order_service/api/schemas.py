"""Request and response schemas of `contracts/openapi/order.yaml`."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from order_service.domain.order import ChangeOp, ItemChange, RequestedItem
from order_service.domain.status import OrderStatus

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
Id = Annotated[str, Field(pattern=ID_PATTERN)]
Money = Annotated[int, Field(ge=0)]
Quantity = Annotated[int, Field(ge=1, le=20)]
CustomerRef = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}:.{1,128}$")]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OrderItemInput(_Closed):
    product_id: Id
    qty: Quantity


class CreateOrderRequest(_Closed):
    customer_ref: CustomerRef
    customer_id: Id | None = None
    items: Annotated[list[OrderItemInput], Field(min_length=1, max_length=50)]

    def requested(self) -> list[RequestedItem]:
        return [RequestedItem(item.product_id, item.qty) for item in self.items]


class AddItemChange(_Closed):
    op: Literal["add"]
    product_id: Id
    qty: Quantity


class RemoveItemChange(_Closed):
    op: Literal["remove"]
    product_id: Id


class SetQuantityChange(_Closed):
    op: Literal["set_quantity"]
    product_id: Id
    qty: Quantity


Change = Annotated[AddItemChange | RemoveItemChange | SetQuantityChange, Field(discriminator="op")]


class UpdateOrderItemsRequest(_Closed):
    changes: Annotated[list[Change], Field(min_length=1, max_length=50)]

    def to_domain(self) -> list[ItemChange]:
        return [
            ItemChange(ChangeOp(change.op), change.product_id, getattr(change, "qty", None))
            for change in self.changes
        ]


class OrderItem(BaseModel):
    product_id: Id
    name: Annotated[str, Field(min_length=1)]
    qty: Annotated[int, Field(ge=1)]
    unit_price: Money


class Order(BaseModel):
    order_id: Id
    status: OrderStatus
    items: Annotated[list[OrderItem], Field(min_length=1)]
    total: Money
    currency: Literal["IRT"]
    customer_ref: CustomerRef
    customer_id: Id | None
    created_at: datetime
    updated_at: datetime


class OrderList(BaseModel):
    items: list[Order]
    next_cursor: str | None
