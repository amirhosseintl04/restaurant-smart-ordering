"""Extraction rules: validation (SAD 9.3), the rule-based extractor and the LLM fallback."""

import asyncio

import pytest

from conversation_service.application.extraction import LLMExtractor, RuleBasedExtractor
from conversation_service.application.llm_ports import ChatMessage
from conversation_service.application.prompts import extraction_schema
from conversation_service.application.retrieval import Candidate
from conversation_service.domain.extraction import Intent, validate_extraction
from conversation_service.infrastructure.llm.circuit_breaker import CircuitBreakerLLMProvider
from conversation_service.infrastructure.llm.stub import StubLLMProvider


def cand(pid: str, name: str, *aliases: str) -> Candidate:
    return Candidate(pid, name, aliases, 1000, True, None, None, 1, "lexical")


MENU = [
    cand("p_01", "همبرگر مرغ", "همبر مرغ", "برگر مرغ"),
    cand("p_03", "چیزبرگر", "چیز برگر"),
    cand("p_08", "سیب‌زمینی سرخ‌کرده", "سیب زمینی", "سیبزمینی"),
    cand("p_09", "نوشابه خانواده", "نوشابه بزرگ"),
    cand("p_10", "نوشابه قوطی", "نوشابه کوچیک", "قوطی"),
    cand("p_14", "ساندویچ هات‌داگ", "هات داگ"),
    cand("p_15", "ساندویچ فلافل", "فلافل"),
    cand("p_16", "چلوکباب کوبیده", "کوبیده"),
    cand("p_11", "دوغ"),
]


def extract(text: str, menu=MENU):
    return asyncio.run(RuleBasedExtractor().extract("rest_42", text, menu))


def lines(text: str) -> dict[str, int]:
    result = extract(text)
    assert result.intent is Intent.ADD_ITEMS
    return {i.product_id: i.qty for i in result.items}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("دو تا همبر مرغ با یه نوشابه خانواده", {"p_01": 2, "p_09": 1}),
        ("یه چیزبرگر و دوتا سیب زمینی لطفا", {"p_03": 1, "p_08": 2}),
        ("دوتا کوبیده با دوغ", {"p_16": 2, "p_11": 1}),
        ("۲تا هات داگ و ۲ تا نوشابه کوچیک", {"p_14": 2, "p_10": 2}),
        ("چهار تا فلافل میخوام", {"p_15": 4}),
        ("همبر مرغ ۳ تا و دوغ", {"p_01": 3, "p_11": 1}),
        ("فلافل 2 و دوغ", {"p_15": 2, "p_11": 1}),
        ("نوشابه خانواده", {"p_09": 1}),
    ],
)
def test_rule_based_quantities(text: str, expected: dict[str, int]) -> None:
    assert lines(text) == expected


def test_items_follow_message_order() -> None:
    result = extract("یه دوغ و دو تا همبر مرغ")
    assert [i.product_id for i in result.items] == ["p_11", "p_01"]


def test_longest_name_wins_over_shorter_alias() -> None:
    assert lines("یه نوشابه قوطی") == {"p_10": 1}


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("سیب زمینی چنده؟", Intent.ASK_INFO),
        ("قیمت دوغ چقدره", Intent.ASK_INFO),
        ("سفارشم کجاست؟", Intent.ORDER_STATUS),
        ("کنسلش کن", Intent.CANCEL_ORDER),
        ("دوغ رو حذف کن", Intent.REMOVE_ITEM),
        ("هوا امروز چطوره؟", Intent.OUT_OF_SCOPE),
    ],
)
def test_rule_based_intents(text: str, intent: Intent) -> None:
    assert extract(text).intent is intent


def test_no_candidates_is_out_of_scope() -> None:
    assert extract("دو تا همبر مرغ", []).intent is Intent.OUT_OF_SCOPE


def test_ambiguous_alias_is_reported_not_guessed() -> None:
    menu = [cand("a", "نوشابه کوچک", "نوشابه"), cand("b", "نوشابه بزرگ", "نوشابه")]
    result = extract("یه نوشابه", menu)
    assert result.needs_clarification
    assert result.unresolved_mentions == ("نوشابه",)


# --- bare alias vs full names, unmatched phrases ---

BURGERS = [
    cand("p_12", "همبرگر مرغ", "همبر", "همبرگر"),
    cand("p_13", "همبرگر گوشت", "همبر گوشت"),
    cand("p_14", "چیزبرگر", "چیز برگر"),
    cand("p_09", "نوشابه خانواده", "نوشابه"),
]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("دو تا همبرگر گوشت", {"p_13": 2}),
        ("دو تا همبرگر گوشت با یه نوشابه", {"p_13": 2, "p_09": 1}),
        ("دو تا همبر گوشت", {"p_13": 2}),
        ("یه چیزبرگر", {"p_14": 1}),
        ("دو تا همبر با یه نوشابه خانواده", {"p_12": 2, "p_09": 1}),
        ("سه تا همبرگر", {"p_12": 3}),
    ],
)
def test_longest_span_wins_so_bare_alias_never_double_orders(text, expected) -> None:
    result = extract(text, BURGERS)
    assert {i.product_id: i.qty for i in result.items} == expected
    assert result.unmatched_mentions == ()


def test_unmatched_phrase_is_reported_and_rest_still_ordered() -> None:
    result = extract("دو تا قورمه سبزی با یه نوشابه خانواده", BURGERS)
    assert [(i.product_id, i.qty) for i in result.items] == [("p_09", 1)]
    assert result.unmatched_mentions == ("قورمه سبزی",)
    assert not result.needs_clarification


def test_nothing_understood_stays_out_of_scope() -> None:
    result = extract("دو تا قورمه سبزی", BURGERS)
    assert result.intent is Intent.OUT_OF_SCOPE
    assert result.unmatched_mentions == ()


@pytest.mark.parametrize(
    "text",
    [
        "سلام یه همبر مرغ میخوام",
        "دو تا همبرگر گوشت بده لطفا",
        "یه چیزبرگر و یه نوشابه برام بیار",
        "سلام، دو تا همبرگر برای شام",
        "یه همبرگر هم اضافه کن",
    ],
)
def test_no_unmatched_phrase_on_clean_messages(text) -> None:
    assert extract(text, BURGERS).unmatched_mentions == ()


# --- validation (SAD 9.3) ---


def raw(items, unresolved=(), confidence=0.95, intent="add_items"):
    return {
        "intent": intent,
        "items": items,
        "unresolved_mentions": list(unresolved),
        "confidence": confidence,
    }


def item(pid="p_01", qty=2):
    return {"product_id": pid, "mention": "همبر", "qty": qty}


def test_valid_extraction_passes() -> None:
    result = validate_extraction(raw([item()]), ["p_01"])
    assert not result.needs_clarification
    assert result.items[0].qty == 2


def test_product_outside_candidates_becomes_unresolved() -> None:
    result = validate_extraction(raw([item("p_99")]), ["p_01"])
    assert result.items == ()
    assert result.needs_clarification


@pytest.mark.parametrize("qty", [0, 21, -1, True, 2.5])
def test_quantity_outside_1_to_20_asks(qty) -> None:
    assert validate_extraction(raw([item(qty=qty)]), ["p_01"]).needs_clarification


def test_unresolved_mentions_ask() -> None:
    assert validate_extraction(raw([item()], ["پیتزا"]), ["p_01"]).needs_clarification


def test_confidence_below_threshold_asks() -> None:
    assert validate_extraction(raw([item()], confidence=0.69), ["p_01"]).needs_clarification
    assert not validate_extraction(raw([item()], confidence=0.7), ["p_01"]).needs_clarification


def test_unknown_intent_is_rejected() -> None:
    with pytest.raises(ValueError):
        validate_extraction(raw([], intent="refund"), [])


def test_schema_restricts_product_id_to_candidates() -> None:
    schema = extraction_schema(["p_01", "p_09"])
    assert schema["properties"]["items"]["items"]["properties"]["product_id"]["enum"] == [
        "p_01",
        "p_09",
    ]
    assert extraction_schema([])["properties"]["items"]["maxItems"] == 0


# --- LLM extractor and fallback ---


def llm_extract(llm, text="دو تا همبر مرغ با یه نوشابه خانواده"):
    extractor = LLMExtractor(llm, RuleBasedExtractor(), timeout=1)
    return asyncio.run(extractor.extract("rest_42", text, MENU))


def test_llm_answer_is_validated_and_used() -> None:
    llm = StubLLMProvider(raw([item("p_01", 2), item("p_09", 1)]))
    result = llm_extract(llm)
    assert {i.product_id: i.qty for i in result.items} == {"p_01": 2, "p_09": 1}


def test_customer_text_only_in_user_message() -> None:
    llm = StubLLMProvider(raw([item()]))
    llm_extract(llm, "دو تا همبر مرغ")
    system, user = llm.calls[0]
    assert (system.role, user.role) == ("system", "user")
    assert "همبر" not in system.content
    assert "دو تا همبر مرغ" in user.content
    assert "p_01" in user.content
    assert isinstance(system, ChatMessage)


def test_llm_error_falls_back_to_rules() -> None:
    result = llm_extract(StubLLMProvider(fail=True))
    assert {i.product_id: i.qty for i in result.items} == {"p_01": 2, "p_09": 1}


def test_unusable_llm_answer_falls_back_to_rules() -> None:
    result = llm_extract(StubLLMProvider({"nothing": "useful"}))
    assert result.intent is Intent.ADD_ITEMS
    assert len(result.items) == 2


def test_open_breaker_uses_fallback_without_calling_llm() -> None:
    inner = StubLLMProvider(fail=True)
    breaker = CircuitBreakerLLMProvider(inner, failure_threshold=1, open_seconds=60)
    llm_extract(breaker)  # first failure opens the circuit
    assert breaker.is_open
    calls = len(inner.calls)
    result = llm_extract(breaker)
    assert len(inner.calls) == calls
    assert len(result.items) == 2
