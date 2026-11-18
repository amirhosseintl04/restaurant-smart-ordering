"""Demo menu of tenant rest_42: the items of the contract examples (backlog I1-08).

A data migration, so it runs exactly once per database and is recorded in
`alembic_version`; the downgrade removes only rows of `rest_42`. The data is inlined (not
imported from the package) so the migration never changes when the code does. Customer-facing
names are Persian on purpose.

The promotion window ends far in the future so the demo promotion is active whenever the stack
is started; the contract example shows an earlier `valid_until`.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-18
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT = "rest_42"

categories = sa.table(
    "categories",
    sa.column("tenant_id", sa.String),
    sa.column("category_id", sa.String),
    sa.column("name", sa.String),
)
menu_items = sa.table(
    "menu_items",
    sa.column("tenant_id", sa.String),
    sa.column("product_id", sa.String),
    sa.column("category_id", sa.String),
    sa.column("name", sa.String),
    sa.column("description", sa.Text),
    sa.column("price", sa.Integer),
    sa.column("is_available", sa.Boolean),
)
item_aliases = sa.table(
    "item_aliases",
    sa.column("tenant_id", sa.String),
    sa.column("product_id", sa.String),
    sa.column("alias", sa.String),
    sa.column("position", sa.Integer),
)
promotions = sa.table(
    "promotions",
    sa.column("tenant_id", sa.String),
    sa.column("promotion_id", sa.String),
    sa.column("product_id", sa.String),
    sa.column("discount", sa.Integer),
    sa.column("valid_from", sa.DateTime(timezone=True)),
    sa.column("valid_until", sa.DateTime(timezone=True)),
)
complement_rules = sa.table(
    "complement_rules",
    sa.column("tenant_id", sa.String),
    sa.column("product_id", sa.String),
    sa.column("complement_product_id", sa.String),
    sa.column("priority", sa.Integer),
)


def _aliases(product_id: str, names: list[str]) -> list[dict]:
    return [
        {"tenant_id": TENANT, "product_id": product_id, "alias": name, "position": position}
        for position, name in enumerate(names)
    ]


def upgrade() -> None:
    op.bulk_insert(
        categories,
        [
            {"tenant_id": TENANT, "category_id": "c_burger", "name": "برگر"},
            {"tenant_id": TENANT, "category_id": "c_starter", "name": "پیش‌غذا"},
            {"tenant_id": TENANT, "category_id": "c_drink", "name": "نوشیدنی"},
        ],
    )
    op.bulk_insert(
        menu_items,
        [
            {
                "tenant_id": TENANT,
                "product_id": "p_12",
                "category_id": "c_burger",
                "name": "همبرگر مرغ",
                "description": "فیله مرغ گریل‌شده، کاهو، گوجه و سس مخصوص",
                "price": 185000,
                "is_available": True,
            },
            {
                "tenant_id": TENANT,
                "product_id": "p_31",
                "category_id": "c_drink",
                "name": "نوشابه خانواده",
                "description": "",
                "price": 40000,
                "is_available": True,
            },
            {
                "tenant_id": TENANT,
                "product_id": "p_44",
                "category_id": "c_starter",
                "name": "سیب‌زمینی سرخ‌کرده",
                "description": "",
                "price": 60000,
                "is_available": True,
            },
        ],
    )
    op.bulk_insert(
        item_aliases,
        _aliases("p_12", ["همبر مرغ", "برگر مرغ", "چیکن برگر"])
        + _aliases("p_31", ["نوشابه", "نوشابه بزرگ"])
        + _aliases("p_44", ["سیب زمینی", "فرنچ فرایز"]),
    )
    op.bulk_insert(
        promotions,
        [
            {
                "tenant_id": TENANT,
                "promotion_id": "promo_7",
                "product_id": "p_44",
                "discount": 20,
                "valid_from": datetime(2026, 11, 1, tzinfo=UTC),
                "valid_until": datetime(2030, 12, 31, 20, 30, tzinfo=UTC),
            }
        ],
    )
    op.bulk_insert(
        complement_rules,
        [
            {
                "tenant_id": TENANT,
                "product_id": "p_12",
                "complement_product_id": "p_44",
                "priority": 1,
            },
            {
                "tenant_id": TENANT,
                "product_id": "p_12",
                "complement_product_id": "p_31",
                "priority": 2,
            },
        ],
    )


def downgrade() -> None:
    for table in (complement_rules, promotions, item_aliases, menu_items, categories):
        op.execute(table.delete().where(table.c.tenant_id == TENANT))
