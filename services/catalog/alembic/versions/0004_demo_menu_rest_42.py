"""Richer demo menu of tenant rest_42: 17 more items, complements and promotions (demo task).

Data only. Rows are inserted where missing (idempotent); the three items of 0002 (p_12, p_31,
p_44), their promotion and complements are not touched. Promotions end far in the future so
they are active whenever the stack starts. Customer-facing names are Persian on purpose.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-19
"""

from collections.abc import Sequence
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT = "rest_42"

CATEGORIES = [("c_kebab", "کباب"), ("c_pizza", "پیتزا"), ("c_dessert", "دسر")]

# (product_id, category_id, name, price, aliases)
ITEMS = [
    ("p_13", "c_burger", "همبرگر گوشت", 230000, ["همبر گوشت", "برگر گوشت", "همبرگر گوشتی"]),
    ("p_14", "c_burger", "چیزبرگر", 215000, ["چیز برگر", "برگر پنیری", "همبر پنیری"]),
    ("p_45", "c_starter", "حلقه پیاز", 55000, ["پیاز سرخ‌کرده", "اونیون رینگ"]),
    ("p_46", "c_starter", "سالاد فصل", 50000, ["سالاد", "سالاد کاهو"]),
    ("p_47", "c_starter", "ناگت مرغ", 120000, ["ناگت", "چیکن ناگت"]),
    ("p_61", "c_kebab", "کباب کوبیده", 280000, ["کوبیده", "چلو کوبیده", "چلوکباب کوبیده"]),
    ("p_62", "c_kebab", "جوجه کباب", 320000, ["جوجه", "چلو جوجه", "جوجه کبابی"]),
    ("p_63", "c_kebab", "کباب برگ", 450000, ["برگ", "چلو برگ"]),
    ("p_71", "c_pizza", "پیتزا مخصوص", 340000, ["مخصوص", "پیتزا ویژه"]),
    ("p_72", "c_pizza", "پیتزا پپرونی", 310000, ["پپرونی", "پیتزا پپرونی"]),
    ("p_73", "c_pizza", "پیتزا مرغ و قارچ", 295000, ["پیتزا مرغ قارچ", "مرغ و قارچ"]),
    ("p_32", "c_drink", "دوغ", 30000, ["دوغ محلی", "دوغ ساده"]),
    ("p_33", "c_drink", "آب معدنی", 15000, ["آب", "آب معدنی کوچک"]),
    ("p_34", "c_drink", "لیموناد", 55000, ["لیمونات", "لیموناد خونگی"]),
    ("p_81", "c_dessert", "تیرامیسو", 95000, ["تیرا میسو", "تیرمیسو"]),
    ("p_82", "c_dessert", "براونی", 85000, ["براونی شکلاتی", "برانی"]),
    ("p_83", "c_dessert", "بستنی سنتی", 70000, ["بستنی", "بستنی زعفرانی"]),
]

# (promotion_id, product_id, discount percent)
PROMOTIONS = [("promo_8", "p_81", 15), ("promo_9", "p_45", 25), ("promo_10", "p_33", 10)]

# (product_id, complement_product_id, priority); 1 is suggested first
COMPLEMENTS = [
    ("p_13", "p_44", 1),
    ("p_13", "p_31", 2),
    ("p_14", "p_44", 1),
    ("p_14", "p_31", 2),
    ("p_61", "p_32", 1),
    ("p_61", "p_83", 2),
    ("p_62", "p_32", 1),
    ("p_62", "p_46", 2),
    ("p_63", "p_32", 1),
    ("p_63", "p_83", 2),
    ("p_71", "p_34", 1),
    ("p_71", "p_81", 2),
    ("p_72", "p_34", 1),
    ("p_72", "p_81", 2),
    ("p_73", "p_34", 1),
    ("p_73", "p_81", 2),
    ("p_82", "p_81", 1),
    ("p_47", "p_31", 1),
]


def _insert_missing(table: str, key: dict, row: dict) -> None:
    bind = op.get_bind()
    where = " AND ".join(f"{column} = :{column}" for column in key)
    if bind.execute(sa.text(f"SELECT 1 FROM {table} WHERE {where}"), key).first() is not None:
        return
    columns = ", ".join(row)
    values = ", ".join(f":{column}" for column in row)
    bind.execute(sa.text(f"INSERT INTO {table} ({columns}) VALUES ({values})"), row)


def upgrade() -> None:
    for category_id, name in CATEGORIES:
        key = {"tenant_id": TENANT, "category_id": category_id}
        _insert_missing("categories", key, {**key, "name": name})
    for product_id, category_id, name, price, aliases in ITEMS:
        key = {"tenant_id": TENANT, "product_id": product_id}
        _insert_missing(
            "menu_items",
            key,
            {
                **key,
                "category_id": category_id,
                "name": name,
                "description": "",
                "price": price,
                "is_available": True,
            },
        )
        for position, alias in enumerate(aliases):
            alias_key = {**key, "alias": alias}
            _insert_missing("item_aliases", alias_key, {**alias_key, "position": position})
    for promotion_id, product_id, discount in PROMOTIONS:
        key = {"tenant_id": TENANT, "promotion_id": promotion_id}
        _insert_missing(
            "promotions",
            key,
            {
                **key,
                "product_id": product_id,
                "discount": discount,
                "valid_from": datetime(2026, 11, 1, tzinfo=UTC),
                "valid_until": datetime(2030, 12, 31, 20, 30, tzinfo=UTC),
            },
        )
    for product_id, complement_id, priority in COMPLEMENTS:
        key = {
            "tenant_id": TENANT,
            "product_id": product_id,
            "complement_product_id": complement_id,
        }
        _insert_missing("complement_rules", key, {**key, "priority": priority})


def downgrade() -> None:
    bind = op.get_bind()
    product_ids = [item[0] for item in ITEMS]
    for table, column, ids in (
        ("complement_rules", "product_id", product_ids),
        ("promotions", "promotion_id", [p[0] for p in PROMOTIONS]),
        ("item_aliases", "product_id", product_ids),
        ("menu_items", "product_id", product_ids),
        ("categories", "category_id", [c[0] for c in CATEGORIES]),
    ):
        marks = ", ".join(f":i{n}" for n in range(len(ids)))
        values = {"t": TENANT, **{f"i{n}": value for n, value in enumerate(ids)}}
        bind.execute(
            sa.text(f"DELETE FROM {table} WHERE tenant_id = :t AND {column} IN ({marks})"),
            values,
        )
