"""Unit tests for Persian text normalization (I2-02). Persian strings are sample data."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from conversation_service.domain.normalization import (
    NUMBER_WORDS,
    NormalizedText,
    convert_number_words,
    normalize,
    normalize_chars,
    normalize_text,
)

Z = "‌"

CASES = [
    # golden-set style messages
    ("دو تا همبر مرغ با یه نوشابه خانواده", "2 تا همبر مرغ با 1 نوشابه خانواده"),
    ("۳ تا پیتزا پپرونی بزرگ میخوام", "3 تا پیتزا پپرونی بزرگ میخوام"),
    ("یه چیزبرگر و دوتا سیب زمینی لطفا", "1 چیزبرگر و 2 تا سیب زمینی لطفا"),
    ("سلام، میشه ۱ عدد جوجه کباب برام بفرستین؟", "سلام, میشه 1 عدد جوجه کباب برام بفرستین?"),
    ("یه پیتزا میخوام", "1 پیتزا میخوام"),
    ("همبرگر", "همبرگر"),
    ("۲تا هات داگ و ۲ تا نوشابه قوطی", "2 تا هات داگ و 2 تا نوشابه قوطی"),
    ("چهار تا فلافل میخوام", "4 تا فلافل میخوام"),
    ("سی تا همبرگر گوشت", "30 تا همبرگر گوشت"),
    (
        f"پیتزا پپرونی ۲ تا، سیب{Z}زمینی ۱ دونه، دوغ ۳ تا",
        f"پیتزا پپرونی 2 تا, سیب{Z}زمینی 1 دونه, دوغ 3 تا",
    ),
    ("یه دونه از اون سالاده که با کاهو", "1 دونه از اون سالاده که با کاهو"),
    ("هم برگر مرغ ميخوام دو تا", "هم برگر مرغ میخوام 2 تا"),
    ("یه فلافل با سیب زمینی و ی نوشابه قوطی", "1 فلافل با سیب زمینی و ی نوشابه قوطی"),
    ("وضعیت سفارش ۵۰۱", "وضعیت سفارش 501"),
    ("دوتا مرغ سوخاری و یه سزار", "2 تا مرغ سوخاری و 1 سزار"),
    ("پیتزا ۲ تا مخصوص", "پیتزا 2 تا مخصوص"),
    ("چیز برگر رو کن ۴ تا", "چیز برگر رو کن 4 تا"),
    ("همبرگرا رو کن سه تا", "همبرگرا رو کن 3 تا"),
    (
        "من ۲ تا جوجه کباب سفارش داده بودم، یکیش رو کم کن",
        "من 2 تا جوجه کباب سفارش داده بودم, یکیش رو کم کن",
    ),
    (f"سه{Z}تا پیتزا", "3 تا پیتزا"),
    (f"پنج{Z}تا دوغ", "5 تا دوغ"),
    # letter variants
    ("كباب", "کباب"),
    ("ميخوام", "میخوام"),
    ("موسى", "موسی"),
    ("خانة", "خانه"),
    ("خانۀ", "خانه"),
    ("خانہ", "خانه"),
    ("أب", "اب"),
    # tatweel and diacritics
    ("همبـــرگر", "همبرگر"),
    ("نُوشَابِه", "نوشابه"),
    # digits
    ("٣ تا دوغ", "3 تا دوغ"),
    ("۱۰ تا نوشابه قوطی برای مهمونی", "10 تا نوشابه قوطی برای مهمونی"),
    # ZWNJ
    (f"سیب{Z}{Z}زمینی", f"سیب{Z}زمینی"),
    (f"{Z}دوغ{Z} خوبه", "دوغ خوبه"),
    (f"دوغ {Z} خوبه", "دوغ خوبه"),
    (f"می{Z}خوام", f"می{Z}خوام"),
    # whitespace and controls
    ("  دوغ \n\t  بیار  ", "دوغ بیار"),
    ("دوغ بیار", "دوغ بیار"),
    ("دوغ\u0000\u0007 بیار", "دوغ بیار"),
    ("‏دوغ‎", "دوغ"),
    # Latin
    ("Pizza Pepperoni", "pizza pepperoni"),
    ("۲ تا Cheese برگر", "2 تا cheese برگر"),
    ("Ｐｉｚｚａ １２", "pizza 12"),
    # punctuation
    ("کوبیده؟!", "کوبیده?!"),
    ("«دوغ»", '"دوغ"'),
    ("چی…", "چی..."),
    ("۱٫۵", "1.5"),
    ("دوغ؛ سس", "دوغ; سس"),
    # edge cases
    ("", ""),
    ("   \n ", ""),
    ("؟؟؟", "???"),
    ("...", "..."),
    ("دوغ 🥤 لطفا 🙏", "دوغ 🥤 لطفا 🙏"),
]


@pytest.mark.parametrize(("raw", "expected"), CASES)
def test_normalize_text_expected(raw: str, expected: str) -> None:
    assert normalize_text(raw) == expected


def test_case_count() -> None:
    assert len(CASES) >= 40


@pytest.mark.parametrize(("raw", "expected"), CASES)
def test_idempotent_on_cases(raw: str, expected: str) -> None:
    once = normalize_text(raw)
    assert normalize_text(once) == once


def test_returns_original_and_normalized() -> None:
    raw = "۳ تا  پیتزا"
    assert normalize(raw) == NormalizedText(original=raw, normalized="3 تا پیتزا")


def test_number_words_can_be_disabled() -> None:
    assert normalize_text("دو تا دوغ", number_words=False) == "دو تا دوغ"
    assert normalize("دو تا دوغ", number_words=False).normalized == "دو تا دوغ"


def test_long_message_idempotent_and_collapsed() -> None:
    raw = "همبرگر  " * 70
    assert len(raw) >= 500
    out = normalize_text(raw)
    assert out == " ".join(["همبرگر"] * 70)
    assert normalize_text(out) == out


def test_mixed_latin_persian_and_emoji_idempotent() -> None:
    raw = "Hello سلام 😀 ۲ تا Pizza‍🍕 ي"
    once = normalize_text(raw)
    assert normalize_text(once) == once
    assert "pizza" in once


# number words


@pytest.mark.parametrize(
    ("word", "digit"),
    [
        ("یک", 1),
        ("یه", 1),
        ("یکی", 1),
        ("دو", 2),
        ("سه", 3),
        ("چهار", 4),
        ("پنج", 5),
        ("شش", 6),
        ("شیش", 6),
        ("هفت", 7),
        ("هشت", 8),
        ("ده", 10),
        ("بیست", 20),
        ("سی", 30),
    ],
)
def test_number_word_table(word: str, digit: int) -> None:
    assert NUMBER_WORDS[word] == digit
    assert convert_number_words(f"{word} همبرگر") == f"{digit} همبرگر"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("دوتا سیب", "2 تا سیب"),
        ("یه دونه سالاد", "1 دونه سالاد"),
        ("دو عدد دوغ", "2 عدد دوغ"),
        ("2تا دوغ", "2 تا دوغ"),
        ("دوتا و سه تا", "2 تا و 3 تا"),
        ("دو, سه", "2, 3"),
    ],
)
def test_counters(raw: str, expected: str) -> None:
    assert convert_number_words(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "نه نمیخوام",  # «نه» is ambiguous (nine / no)
        "ی نوشابه",  # typo, ambiguous
        "یکیش رو کم کن",  # suffixed pronoun
        "سیب زمینی",  # «سی» inside a word
        f"یه{Z}چیزی",  # joined by half-space
        "بیست و یک",  # compound number, not guessed
        "دویست",
        "همبرگر",
    ],
)
def test_ambiguous_forms_left_untouched(raw: str) -> None:
    assert convert_number_words(raw) == raw


def test_no_intent_or_item_interpretation() -> None:
    assert normalize_text("کنسلش کن") == "کنسلش کن"
    assert normalize_text("نوشابه رو حذف کن") == "نوشابه رو حذف کن"


def test_normalize_chars_has_no_number_conversion() -> None:
    assert normalize_chars("دو تا ۲") == "دو تا 2"


# golden set corpus


def _golden_messages() -> list[str]:
    for parent in Path(__file__).resolve().parents:
        path = parent / "docs" / "ai" / "golden-set-v0.md"
        if path.exists():
            rows = re.findall(r"^\| (\d+) \| (.+?) \| ", path.read_text("utf-8"), re.M)
            return [msg for _, msg in rows]
    return []


def test_golden_set_idempotent_and_clean() -> None:
    messages = _golden_messages()
    if not messages:
        pytest.skip("golden set document not found")
    assert len(messages) == 50
    for msg in messages:
        out = normalize_text(msg)
        assert normalize_text(out) == out
        assert out == out.strip()
        assert "  " not in out
        assert not re.search("[۰-۹٠-٩يك]", out)
