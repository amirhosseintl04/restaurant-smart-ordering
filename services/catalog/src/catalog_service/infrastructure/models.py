"""Tables of `catalog_db` (SAD 8.1). Every tenant-data table has `tenant_id` (SAD 8.2).

Product, category and promotion IDs are opaque strings unique per tenant, so the keys are
composite `(tenant_id, <id>)` and every foreign key carries `tenant_id` too: a row can never
point at another tenant's row.
"""

from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from platform_lib.outbox import OutboxMixin, ProcessedEventMixin

ID_LENGTH = 64


class Base(DeclarativeBase):
    pass


class Category(Base):
    __tablename__ = "categories"

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    category_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    name: Mapped[str] = mapped_column(String(100))


class MenuItemRow(Base):
    __tablename__ = "menu_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "category_id"], ["categories.tenant_id", "categories.category_id"]
        ),
        CheckConstraint("price >= 0", name="ck_menu_items_price_non_negative"),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    category_id: Mapped[str] = mapped_column(String(ID_LENGTH))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="", server_default="")
    price: Mapped[int] = mapped_column(Integer)
    is_available: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true")


class ItemAlias(Base):
    __tablename__ = "item_aliases"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["menu_items.tenant_id", "menu_items.product_id"],
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    alias: Mapped[str] = mapped_column(String(200), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class PromotionRow(Base):
    __tablename__ = "promotions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["menu_items.tenant_id", "menu_items.product_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("discount BETWEEN 1 AND 100", name="ck_promotions_discount_range"),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    promotion_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(ID_LENGTH))
    discount: Mapped[int] = mapped_column(Integer)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # NULL while active; set once PromotionExpired was published (I2-03a).
    expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=None)


class ComplementRule(Base):
    __tablename__ = "complement_rules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["menu_items.tenant_id", "menu_items.product_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "complement_product_id"],
            ["menu_items.tenant_id", "menu_items.product_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint("priority >= 1", name="ck_complement_rules_priority_positive"),
    )

    tenant_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    complement_product_id: Mapped[str] = mapped_column(String(ID_LENGTH), primary_key=True)
    priority: Mapped[int] = mapped_column(Integer)


class Outbox(OutboxMixin, Base):
    """Catalog publishes menu and promotion events (SAD 4.2, 6.3, ADR-10)."""


class ProcessedEvent(ProcessedEventMixin, Base):
    """Catalog consumes `restaurant.*` (SAD 7.3); the consumer arrives with the runner."""
