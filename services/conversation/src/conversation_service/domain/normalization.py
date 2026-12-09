"""Persian text normalization for retrieval and extraction (SAD 2.3 C-06, 9.1).

Pure functions, no I/O. This module only cleans characters and rewrites quantity words
into digits. It never interprets intent, items, prices or availability (SAD 9, ADR-07).

Two layers:
- ``normalize_chars``: Unicode and letter/digit/punctuation cleanup.
- ``convert_number_words``: quantity words to ASCII digits (table-driven).
``normalize`` applies both and keeps the original text; ``normalize_text`` returns the string.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

ZWNJ = "‌"

# Letter variants folded to the standard Persian letter.
_LETTER_MAP = {
    "ي": "ی",  # Arabic yeh -> Persian yeh
    "ى": "ی",  # alef maksura -> Persian yeh
    "ك": "ک",  # Arabic kaf -> Persian keheh
    "ە": "ه",  # ae
    "ۀ": "ه",  # heh with yeh above
    "ة": "ه",  # teh marbuta
    "ہ": "ه",  # heh goal
    "ھ": "ه",  # heh doachashmee
    "أ": "ا",  # alef with hamza above
    "إ": "ا",  # alef with hamza below
    "ٱ": "ا",  # alef wasla
}

# Punctuation variants folded to ASCII.
_PUNCT_MAP = {
    "،": ",",
    "٬": ",",
    "؛": ";",
    "؟": "?",
    "٫": ".",
    "۔": ".",
    "٪": "%",
    "٭": "*",
    "«": '"',
    "»": '"',
    "“": '"',
    "”": '"',
    "„": '"',
    "‟": '"',
    "‘": "'",
    "’": "'",
    "‚": "'",
    "‛": "'",
    "–": "-",
    "—": "-",
    "―": "-",
    "−": "-",
}

_TRANSLATION: dict[int, str | None] = {ord(k): v for k, v in {**_LETTER_MAP, **_PUNCT_MAP}.items()}
# Persian (U+06F0..) and Arabic-Indic (U+0660..) digits to ASCII.
for _i in range(10):
    _TRANSLATION[0x06F0 + _i] = str(_i)
    _TRANSLATION[0x0660 + _i] = str(_i)
# Lowercase Latin letters only (safe for idempotency).
for _c in range(ord("A"), ord("Z") + 1):
    _TRANSLATION[_c] = chr(_c + 32)
_TRANSLATION[0x0640] = None  # tatweel

_WHITESPACE_CONTROLS = {"\t", "\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f", "\x85"}
_SPACE_AROUND_ZWNJ = re.compile(ZWNJ + r"*\s+" + ZWNJ + "*")
_ZWNJ_RUN = re.compile(ZWNJ + "{2,}")


def _is_arabic_mark(ch: str) -> bool:
    return unicodedata.category(ch) == "Mn" and 0x0600 <= ord(ch) <= 0x06FF


def normalize_chars(text: str) -> str:
    """Character-level cleanup. Idempotent."""
    text = unicodedata.normalize("NFKC", text)
    out: list[str] = []
    for ch in text:
        if ch in _WHITESPACE_CONTROLS:
            out.append(" ")
            continue
        if ch == ZWNJ:
            out.append(ch)
            continue
        if unicodedata.category(ch) in ("Cc", "Cf", "Cs") or _is_arabic_mark(ch):
            continue
        out.append(ch)
    text = "".join(out).translate(_TRANSLATION)
    text = _SPACE_AROUND_ZWNJ.sub(" ", text)
    text = _ZWNJ_RUN.sub(ZWNJ, text)
    text = re.sub(r"\s+", " ", text).strip()
    return text.strip(ZWNJ).strip()


# Quantity words. Ambiguous words are left out on purpose: «نه» (nine or "no"),
# the typo «ی», and compounds such as «بیست و یک».
NUMBER_WORDS: dict[str, int] = {
    "یک": 1,
    "یه": 1,
    "یکی": 1,
    "دو": 2,
    "سه": 3,
    "چهار": 4,
    "پنج": 5,
    "شش": 6,
    "شیش": 6,
    "هفت": 7,
    "هشت": 8,
    "ده": 10,
    "یازده": 11,
    "دوازده": 12,
    "سیزده": 13,
    "چهارده": 14,
    "پانزده": 15,
    "شانزده": 16,
    "هفده": 17,
    "هجده": 18,
    "نوزده": 19,
    "بیست": 20,
    "سی": 30,
}

# Counter words that may follow a quantity: «دو تا», «دوتا», «سه‌تا», «یه دونه».
COUNTERS: tuple[str, ...] = ("تا", "دونه", "عدد")

_WORD_ALT = "|".join(sorted(NUMBER_WORDS, key=len, reverse=True))
_COUNTER_ALT = "|".join(COUNTERS)
_NUMBER_RE = re.compile(
    rf"(?<![\w{ZWNJ}])(?P<word>{_WORD_ALT})"
    rf"(?:[{ZWNJ} ]?(?P<counter>{_COUNTER_ALT}))?(?![\w{ZWNJ}])"
)
_DIGIT_BEFORE_LETTER = re.compile(rf"(?<=\d){ZWNJ}?(?=[؀-ۿ])")


def convert_number_words(text: str) -> str:
    """Rewrite quantity words to digits on already character-normalized text.

    «دوتا» -> «2 تا», «یه دونه» -> «1 دونه», «2تا» -> «2 تا». A word joined to another
    number word by «و» (e.g. «بیست و یک») is left untouched rather than guessed.
    """
    text = _DIGIT_BEFORE_LETTER.sub(" ", text)
    matches = list(_NUMBER_RE.finditer(text))
    skip: set[int] = set()
    for i in range(len(matches) - 1):
        left, right = matches[i], matches[i + 1]
        if left.group("counter") is None and text[left.end() : right.start()] == " و ":
            skip.update((i, i + 1))
    out: list[str] = []
    pos = 0
    for i, m in enumerate(matches):
        if i in skip:
            continue
        out.append(text[pos : m.start()])
        digits = str(NUMBER_WORDS[m.group("word")])
        counter = m.group("counter")
        out.append(f"{digits} {counter}" if counter else digits)
        pos = m.end()
    out.append(text[pos:])
    return "".join(out)


@dataclass(frozen=True, slots=True)
class NormalizedText:
    """The customer's text as received, and its normalized form."""

    original: str
    normalized: str


def normalize(text: str, *, number_words: bool = True) -> NormalizedText:
    """Normalize ``text`` and keep the original."""
    cleaned = normalize_chars(text)
    if number_words:
        cleaned = convert_number_words(cleaned)
    return NormalizedText(original=text, normalized=cleaned)


def normalize_text(text: str, *, number_words: bool = True) -> str:
    """Shortcut returning only the normalized string. Idempotent."""
    return normalize(text, number_words=number_words).normalized
