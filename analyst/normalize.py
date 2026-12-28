"""Deterministic normalisation of product names, prices and texts (no AI)."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional

from rapidfuzz import fuzz

GENERAL_KEY = "umumiy aksiya"  # a store-wide promotion without a specific product

_CYRILLIC = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z",
    "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "x", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sh",
    "ъ": "", "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    "ў": "o", "қ": "q", "ғ": "g", "ҳ": "h",
}
# Transliterated brand names -> usual Latin spelling.
_ALIASES = {
    "galaksi": "galaxy", "gelaksi": "galaxy", "ayfon": "iphone", "aifon": "iphone", "iphon": "iphone",
    "syaomi": "xiaomi", "ksiaomi": "xiaomi", "shaomi": "xiaomi", "syomi": "xiaomi", "redmi": "redmi",
    "xonor": "honor", "epl": "apple", "eppl": "apple", "artel": "artel", "soni": "sony",
    "pleysteyshn": "playstation", "noutbuk": "noutbuk", "eyrpods": "airpods", "aypad": "ipad",
}
_UNITS = {
    "gb": "gb", "tb": "tb", "mb": "mb", "kg": "kg", "g": "g", "gr": "g", "l": "l", "litr": "l",
    "ml": "ml", "sm": "sm", "cm": "sm", "mm": "mm", "m": "m", "w": "w", "vt": "w", "mah": "mah",
}
_NOISE = {"yangi", "original", "novinka", "new", "aksiya", "aktsiya", "chegirma", "skidka", "narxi", "tsena"}
_APOSTROPHES = "'’‘`ʻʼ´"


def translit(text: str) -> str:
    return "".join(_CYRILLIC.get(ch, ch) for ch in text)


def product_key(name: str) -> str:
    """'Смартфон Самсунг Галакси A55 128 ГБ' -> 'smartfon samsung galaxy a55 128gb'."""
    text = unicodedata.normalize("NFKC", name).lower()
    text = translit(text)
    for mark in _APOSTROPHES:
        text = text.replace(mark, "")
    text = re.sub(r"(?<=\d),(?=\d)", ".", text)
    units = "|".join(sorted(_UNITS, key=len, reverse=True))
    # "8/128 gb" and "8+128gb" -> "8gb 128gb"
    text = re.sub(r"\b(\d{1,2})\s*[/+]\s*(\d+)\s*(gb|tb)\b", r"\1gb \2\3", text)
    text = re.sub(rf"\b(\d+(?:\.\d+)?)\s*({units})\b", lambda m: f"{m[1]}{_UNITS[m[2]]}", text)
    text = re.sub(r"(?<=[a-z0-9])\+", " plus ", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    text = re.sub(r"[^a-z0-9.]+", " ", text)
    tokens = [_ALIASES.get(token, token) for token in text.split()]
    kept = [token for token in tokens if token not in _NOISE]
    return " ".join(kept or tokens)[:300]


def digit_tokens(key: str) -> frozenset[str]:
    return frozenset(token for token in key.split() if any(ch.isdigit() for ch in token))


# Words that make a different product: "13 Pro" is not "13 Pro Max".
_VARIANTS = frozenset(
    "pro max plus mini ultra air lite fe se note prime neo edge fold flip classic turbo slim oled qled".split())


def variant_tokens(key: str) -> frozenset[str]:
    return frozenset(key.split()) & _VARIANTS


def _same_words(first: str, second: str) -> bool:
    """The same words in any order, allowing one small typo in a long ordinary word."""
    ours, theirs = first.split(), second.split()
    if len(ours) != len(theirs) or variant_tokens(first) != variant_tokens(second):
        return False
    left = sorted(set(ours) - set(theirs))
    right = sorted(set(theirs) - set(ours))
    if not left and not right:
        return True
    return (
        len(left) == len(right) == 1 and min(len(left[0]), len(right[0])) >= 5
        and fuzz.ratio(left[0], right[0]) >= 80
    )


def canonical_key(key: str, existing: Iterable[str]) -> str:
    """Reuse a known key for the same name with another word order or a typo.

    Model numbers, sizes and variant words must be identical: a wrong merge would
    produce a false price change, a missed merge only a second product line.
    """
    known = sorted(existing)
    if key in known:
        return key
    digits = digit_tokens(key)
    for other in known:
        if digit_tokens(other) == digits and _same_words(key, other):
            return other
    return key


def content_hash(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()


# --- prices ----------------------------------------------------------------

_SP = r"[ \u00a0\u2009\u202f]"
# Grouped number (1 200 000 / 1.200.000 / 1'200'000) or a plain one, with an optional fraction.
_NUM = (
    rf"(?:\d{{1,3}}(?:(?:{_SP}|[.,'’])\d{{3}})+(?!\d)(?:[.,]\d{{1,2}}(?!\d))?|\d+(?:[.,]\d+)?)"
)
_MULT = r"(?:mln|млн|million|миллион|mlrd|млрд|ming|минг|тыс|тысяч|k|к)(?![a-zа-яўқғҳ])"
_CUR = (
    rf"(?:so[{_APOSTROPHES}]?m|soum|sum|сум|сом|сўм|uzs|у\.?{_SP}?е\.?|y\.?e\.?|\$(?!\d)|usd|доллар|dollar|"
    r"rub|руб|₽)"
)
_NUMBER_RE = re.compile(rf"(?<![\d.,])({_NUM}){_SP}*({_MULT})?", re.IGNORECASE)
_PRICE_RE = re.compile(
    rf"(?P<pre>\$|usd{_SP}|₽)?{_SP}*(?<![\d.,])(?P<num>{_NUM}){_SP}*(?P<mult>{_MULT})?\.?"
    rf"(?:{_SP}+(?P<num2>\d{{1,3}}){_SP}*(?P<mult2>ming|минг|тыс|тысяч)(?![a-zа-яўқғҳ])\.?)?"
    rf"{_SP}*(?P<cur>{_CUR})?",
    re.IGNORECASE,
)
_FROM_BEFORE = re.compile(r"(?:\bот|\bfrom|\bboshlab|\bбошлаб|\bначиная с)\s*$", re.IGNORECASE)
_FROM_AFTER = re.compile(
    rf"^[а-яўқғҳa-z{_APOSTROPHES}]*[\s\-]*(?:dan|дан)\b(?:[\s\-]*(?:boshlab|бошлаб|boshlanadi))?"
    r"|^\s*(?:boshlab|бошлаб)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Price:
    amount: float
    currency: Optional[str]
    is_from: bool = False


def _multiplier(word: Optional[str]) -> int:
    if not word:
        return 1
    word = word.lower()
    if word in ("mln", "млн", "million", "миллион"):
        return 1_000_000
    if word in ("mlrd", "млрд"):
        return 1_000_000_000
    return 1_000


def _number(raw: str, multiplied: bool = False) -> float:
    """Parse one number; a lone '.'/',' group before 'mln' is a decimal fraction."""
    text = re.sub(rf"{_SP}|['’]", " ", raw)
    if multiplied and re.fullmatch(r"\d+[.,]\d+", text):
        return float(text.replace(",", "."))
    match = re.fullmatch(r"(\d{1,3}(?:[ .,]\d{3})+)(?:[.,](\d{1,2}))?", text)
    if match:
        return float(re.sub(r"[ .,]", "", match[1]) + ("." + match[2] if match[2] else ""))
    return float(text.replace(",", ".").replace(" ", ""))


def _currency(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    raw = raw.strip().lower()
    if raw in ("$", "usd", "доллар", "dollar") or raw[0] in "yу":
        return "USD"
    if raw in ("rub", "руб", "₽"):
        return "RUB"
    return "UZS"


def find_prices(text: str) -> list[Price]:
    """All amounts written with a currency or with mln/ming."""
    prices = []
    for match in _PRICE_RE.finditer(text):
        mult = match["mult"]
        # "128 k" style multipliers alone are too ambiguous without a currency.
        short = mult and mult.lower() in ("k", "к")
        currency = _currency(match["pre"] or match["cur"])
        if currency is None and (not mult or short):
            continue
        amount = _number(match["num"], bool(mult)) * _multiplier(mult)
        if match["num2"]:
            amount += float(match["num2"]) * 1000
        is_from = bool(
            _FROM_BEFORE.search(text[: match.start()]) or _FROM_AFTER.match(text[match.end():])
        )
        prices.append(Price(round(amount, 2), currency, is_from))
    return prices


def parse_price(text: str) -> Optional[Price]:
    prices = find_prices(text)
    if prices:
        return prices[0]
    match = _NUMBER_RE.search(text)
    if not match:
        return None
    is_from = bool(_FROM_BEFORE.search(text[: match.start()]) or _FROM_AFTER.match(text[match.end():]))
    return Price(_number(match[1], bool(match[2])) * _multiplier(match[2]), None, is_from)


def numbers_in_text(text: str, name: str = "") -> set[float]:
    """Every amount the digits of the text can honestly stand for.

    ``name`` resolves "Redmi 13 990 000 so'm": when the product name itself ends
    with the first digit group, the rest (990 000) is a possible price too.
    """
    found: set[float] = set()
    name_numbers = set(re.findall(r"\d+", name))
    for match in _NUMBER_RE.finditer(text):
        raw, mult = match[1], match[2]
        found.add(round(_number(raw) * _multiplier(mult), 2))
        if mult:
            found.add(round(_number(raw, True) * _multiplier(mult), 2))
        groups = re.split(_SP, raw)
        while len(groups) > 1 and groups[0] in name_numbers and not groups[1].startswith("0"):
            groups = groups[1:]
            found.add(round(_number(" ".join(groups)) * _multiplier(mult), 2))
    found.update(price.amount for price in find_prices(text))
    return found


def amount_in_text(amount: float, text: str, name: str = "") -> bool:
    return any(abs(amount - value) < 0.01 for value in numbers_in_text(text, name))


def name_in_text(name: str, text: str) -> bool:
    """At least half of the name's words (and all its model numbers) are in the text."""
    words = product_key(name).split()
    if not words:
        return False
    # Line by line, because product_key truncates long input.
    squeezed = "".join(product_key(line) for line in text.splitlines()).replace(" ", "")
    if any(token not in squeezed for token in digit_tokens(" ".join(words))):
        return False
    hits = sum(1 for word in words if word in squeezed)
    return hits * 2 >= len(words)


def format_money(amount: float, currency: Optional[str]) -> str:
    text = f"{amount:,.2f}".rstrip("0").rstrip(".").replace(",", " ")
    if currency == "USD":
        return f"${text}"
    return f"{text} ₽" if currency == "RUB" else f"{text} so'm"
