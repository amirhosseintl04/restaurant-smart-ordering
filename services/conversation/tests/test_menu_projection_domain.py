"""Pure rules of the menu projection (SAD 8.3; ADR-16, ADR-17)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from conversation_service.domain.menu_projection import (
    ActivePromotion,
    Complement,
    ItemFacts,
    ProjectedItem,
    build_search_text,
    needs_embedding,
    source_hash,
    with_availability,
    with_item_facts,
    with_promotion,
    with_promotion_expired,
)

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
T1 = T0 + timedelta(minutes=1)
T2 = T0 + timedelta(minutes=2)
FACTS = ItemFacts(
    name="همبرگر مرغ",
    aliases=("همبر مرغ", "چیکن برگر"),
    description="فیله مرغ گریل‌شده",
    category="برگر",
    price=185000,
    complements=(Complement("p_44", 1),),
)
PROMO = ActivePromotion("promo_7", 20, T2 + timedelta(hours=5))


def empty() -> ProjectedItem:
    return ProjectedItem("rest_42", "p_12")


def test_new_row_is_unavailable_and_not_retrievable() -> None:
    item = empty()
    assert item.is_available is False
    assert item.availability_at is None
    assert item.is_retrievable is False


def test_availability_alone_creates_a_row_outside_retrieval() -> None:
    item = with_availability(empty(), True, T0)
    assert item.is_available is True
    assert item.is_retrievable is False
    assert item.name == ""


def test_item_facts_fill_the_row_and_search_text() -> None:
    item = with_item_facts(empty(), FACTS, T0)
    assert item.is_retrievable
    assert item.display_price == 185000
    assert item.search_text == "همبرگر مرغ | همبر مرغ | چیکن برگر | فیله مرغ گریل‌شده"
    assert item.is_available is False  # ADR-16: availability only from its own event


def test_search_text_normalizes_letters_but_keeps_number_words() -> None:
    text = build_search_text("پیتزا دو نفره", ("كباب",), "")
    assert "دو نفره" in text
    assert "کباب" in text


def test_older_item_event_never_overwrites_a_newer_one() -> None:
    newer = with_item_facts(empty(), FACTS, T1)
    older = ItemFacts("نام قدیمی", (), "", "برگر", 1, ())
    assert with_item_facts(newer, older, T0) is newer


def test_older_availability_is_ignored_and_newer_wins() -> None:
    item = with_availability(empty(), False, T1)
    assert with_availability(item, True, T0) is item
    assert with_availability(item, True, T2).is_available is True


def test_groups_are_independent() -> None:
    item = with_availability(with_item_facts(empty(), FACTS, T2), True, T2)
    # an older promotion still applies: its group has no newer fact
    assert with_promotion(item, PROMO, T0).active_promotion == PROMO


def test_expiry_clears_only_the_matching_promotion() -> None:
    item = with_promotion(empty(), PROMO, T0)
    assert with_promotion_expired(item, "promo_other", T1) is item
    assert with_promotion_expired(item, "promo_7", T1).active_promotion is None


def test_expiry_before_activation_blocks_the_older_activation() -> None:
    expired = with_promotion_expired(empty(), "promo_7", T2)
    assert expired.active_promotion is None
    assert with_promotion(expired, PROMO, T1) is expired


def test_older_expiry_does_not_clear_a_newer_activation() -> None:
    item = with_promotion(empty(), PROMO, T2)
    assert with_promotion_expired(item, "promo_7", T1) is item


def test_needs_embedding_only_when_text_changed() -> None:
    item = with_item_facts(empty(), FACTS, T0)
    assert needs_embedding(item)
    embedded = replace(item, embedding_source_hash=source_hash(item.search_text))
    assert not needs_embedding(embedded)
    renamed = with_item_facts(embedded, replace(FACTS, name="چیز برگر"), T1)
    assert needs_embedding(renamed)
    repriced = with_item_facts(embedded, replace(FACTS, price=1), T1)
    assert not needs_embedding(repriced)


def test_row_without_item_facts_is_never_embedded() -> None:
    assert not needs_embedding(with_availability(empty(), True, T0))
