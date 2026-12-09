"""Pure rules of the suggestion engine (SAD 9.4) and its Persian templates."""

from conversation_service.domain.chat import persian_number
from conversation_service.domain.suggestions import (
    Candidate,
    Complement,
    MenuProduct,
    Promotion,
    SuggestionType,
    filter_candidates,
    generate_candidates,
    rank_candidates,
    select_suggestions,
    suggestion_sentence,
)


def product(
    product_id: str,
    *,
    available: bool = True,
    complements: tuple[Complement, ...] = (),
    discount: int | None = None,
) -> MenuProduct:
    return MenuProduct(
        product_id=product_id,
        name=f"name-{product_id}",
        is_available=available,
        complements=complements,
        promotion=Promotion(f"pr_{product_id}", discount) if discount else None,
    )


BURGER = product("p_12", complements=(Complement("p_44", 1), Complement("p_31", 2)))


def ids(candidates: list[Candidate]) -> list[str]:
    return [c.product.product_id for c in candidates]


def test_candidates_are_complements_union_promoted() -> None:
    pool = [product("p_44"), product("p_50", discount=20), product("p_99")]
    found = generate_candidates([BURGER], pool)
    assert ids(found) == ["p_44", "p_50"]  # p_99 is neither a complement nor promoted
    assert [c.priority for c in found] == [1, None]


def test_complement_of_unordered_item_is_not_a_candidate() -> None:
    other = product("p_70", complements=(Complement("p_44", 1),))
    assert (
        generate_candidates(
            [BURGER],
            [product("p_44")],
        )
        != []
    )
    assert generate_candidates([product("p_12")], [product("p_44")]) == []
    assert ids(generate_candidates([other], [product("p_44")])) == ["p_44"]


def test_best_priority_wins_across_ordered_items() -> None:
    second = product("p_13", complements=(Complement("p_44", 5),))
    third = product("p_14", complements=(Complement("p_44", 1),))
    found = generate_candidates([second, third], [product("p_44")])
    assert found[0].priority == 1


def test_duplicate_pool_entries_collapse() -> None:
    both = product("p_44", discount=10)  # a complement that is also promoted
    found = generate_candidates([BURGER], [both, both])
    assert ids(found) == ["p_44"]


def test_filter_drops_unavailable() -> None:
    found = generate_candidates([BURGER], [product("p_44", available=False), product("p_31")])
    kept = filter_candidates(found, ordered_ids=["p_12"], declined_ids=[], suggested_ids=[])
    assert ids(kept) == ["p_31"]


def test_filter_drops_items_already_in_the_order() -> None:
    found = generate_candidates([BURGER], [product("p_44"), product("p_31")])
    kept = filter_candidates(found, ordered_ids=["p_12", "p_44"], declined_ids=[], suggested_ids=[])
    assert ids(kept) == ["p_31"]


def test_filter_drops_declined_in_session() -> None:
    found = generate_candidates([BURGER], [product("p_44"), product("p_31")])
    kept = filter_candidates(found, ordered_ids=[], declined_ids=["p_44"], suggested_ids=[])
    assert ids(kept) == ["p_31"]


def test_filter_drops_already_suggested_for_order() -> None:
    found = generate_candidates([BURGER], [product("p_44"), product("p_31")])
    kept = filter_candidates(found, ordered_ids=[], declined_ids=[], suggested_ids=["p_31"])
    assert ids(kept) == ["p_44"]


def test_rank_priority_first_then_promotion_then_product_id() -> None:
    ordered = product("p_12", complements=(Complement("p_31", 2), Complement("p_44", 1)))
    pool = [
        product("p_60"),
        product("p_55", discount=15),
        product("p_31", discount=50),  # promoted, but priority 2 vs p_44's priority 1
        product("p_44"),
        product("p_50", discount=20),
    ]
    ranked = rank_candidates(generate_candidates([ordered], pool))
    # priority 1, priority 2, then promoted-only by product id (p_60 is not a candidate)
    assert ids(ranked) == ["p_44", "p_31", "p_50", "p_55"]


def test_rank_equal_priority_prefers_promotion_then_id() -> None:
    ordered = product("p_12", complements=(Complement("p_8", 1), Complement("p_7", 1)))
    ordered2 = product("p_13", complements=(Complement("p_9", 1),))
    pool = [product("p_8"), product("p_7"), product("p_9", discount=10)]
    ranked = rank_candidates(generate_candidates([ordered, ordered2], pool))
    assert ids(ranked) == ["p_9", "p_7", "p_8"]


def test_rank_is_stable_regardless_of_input_order() -> None:
    pool = [product("p_2", discount=5), product("p_1", discount=5), product("p_3", discount=5)]
    forward = ids(rank_candidates(generate_candidates([], pool)))
    backward = ids(rank_candidates(generate_candidates([], pool[::-1])))
    assert forward == backward == ["p_1", "p_2", "p_3"]


def test_at_most_one_suggestion_per_reply() -> None:
    pool = [product("p_44"), product("p_31")]
    assert ids(select_suggestions([BURGER], pool)) == ["p_44"]


def test_at_most_two_per_order() -> None:
    pool = [product("p_44"), product("p_31")]
    assert ids(select_suggestions([BURGER], pool, suggested_ids=["p_44"])) == ["p_31"]
    assert select_suggestions([BURGER], pool, suggested_ids=["p_44", "p_70"]) == []


def test_nothing_to_suggest() -> None:
    assert select_suggestions([BURGER], []) == []
    assert select_suggestions([BURGER], [product("p_44", available=False)]) == []


def test_type_is_promotion_when_promoted_else_complement() -> None:
    plain = select_suggestions([BURGER], [product("p_44")])[0]
    promo = select_suggestions([BURGER], [product("p_44", discount=20)])[0]
    assert plain.type is SuggestionType.COMPLEMENT
    assert promo.type is SuggestionType.PROMOTION  # a complement that is also promoted


def test_templates_name_product_and_discount() -> None:
    promo = select_suggestions([BURGER], [product("p_44", discount=20)])[0]
    text = suggestion_sentence(promo)
    assert "name-p_44" in text
    assert persian_number(20) in text
    assert "۲۰٪" in text
    plain = suggestion_sentence(select_suggestions([BURGER], [product("p_44")])[0])
    assert "name-p_44" in plain
    assert "٪" not in plain


def test_action_idempotency_key_appends_action_and_hashes_when_long() -> None:
    from conversation_service.domain.chat import idempotency_key

    assert idempotency_key("bale", "981", "m-2", action="accept_suggestion") == (
        "bale:981:m-2:accept_suggestion"
    )
    long_key = idempotency_key("bale", "981", "m" * 250, action="accept_suggestion")
    assert long_key.startswith("sha256:")
    assert long_key == idempotency_key("bale", "981", "m" * 250, action="accept_suggestion")
    assert long_key != idempotency_key("bale", "981", "m" * 250)
