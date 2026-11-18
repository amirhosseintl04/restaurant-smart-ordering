"""Request and response schemas of `contracts/openapi/catalog.yaml`."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from catalog_service.domain.menu import MenuItem, PriceQuote, Promotion, QuoteLine

Id = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Money = Annotated[int, Field(ge=0)]
DiscountPercent = Annotated[int, Field(ge=1, le=100)]


class PriceQuoteRequestItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    product_id: Id
    qty: Annotated[int, Field(ge=1)]


class PriceQuoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: Annotated[list[PriceQuoteRequestItem], Field(min_length=1, max_length=50)]


class AppliedPromotion(BaseModel):
    promotion_id: Id
    discount: DiscountPercent


class QuotedItem(BaseModel):
    product_id: Id
    name: str
    is_available: bool
    list_price: Money
    unit_price: Money
    promotion: AppliedPromotion | None

    @classmethod
    def from_domain(cls, line: QuoteLine) -> "QuotedItem":
        promotion = line.promotion
        return cls(
            product_id=line.product_id,
            name=line.name,
            is_available=line.is_available,
            list_price=line.list_price,
            unit_price=line.unit_price,
            promotion=(
                AppliedPromotion(promotion_id=promotion.promotion_id, discount=promotion.discount)
                if promotion
                else None
            ),
        )


class PriceQuoteResponse(BaseModel):
    currency: Literal["IRT"] = "IRT"
    quoted_at: datetime
    items: list[QuotedItem]
    unknown_items: list[Id]

    @classmethod
    def from_domain(cls, quote: PriceQuote, quoted_at: datetime) -> "PriceQuoteResponse":
        return cls(
            quoted_at=quoted_at,
            items=[QuotedItem.from_domain(line) for line in quote.items],
            unknown_items=list(quote.unknown_items),
        )


class ActivePromotion(BaseModel):
    promotion_id: Id
    discount: DiscountPercent
    valid_until: datetime

    @classmethod
    def from_domain(cls, promotion: Promotion) -> "ActivePromotion":
        return cls(
            promotion_id=promotion.promotion_id,
            discount=promotion.discount,
            valid_until=promotion.valid_until,
        )


class ComplementSchema(BaseModel):
    model_config = ConfigDict(title="Complement")

    product_id: Id
    priority: Annotated[int, Field(ge=1)]


class SnapshotItem(BaseModel):
    product_id: Id
    name: str
    aliases: list[str]
    description: str
    category: str
    price: Money
    is_available: bool
    active_promotion: ActivePromotion | None
    complements: list[ComplementSchema]

    @classmethod
    def from_domain(cls, item: MenuItem, now: datetime) -> "SnapshotItem":
        promotion = item.active_promotion(now)
        return cls(
            product_id=item.product_id,
            name=item.name,
            aliases=list(item.aliases),
            description=item.description,
            category=item.category,
            price=item.price,
            is_available=item.is_available,
            active_promotion=ActivePromotion.from_domain(promotion) if promotion else None,
            complements=[
                ComplementSchema(product_id=c.product_id, priority=c.priority)
                for c in item.sorted_complements()
            ],
        )


class CatalogSnapshot(BaseModel):
    generated_at: datetime
    items: list[SnapshotItem]
    next_cursor: str | None
