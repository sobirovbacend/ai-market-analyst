"""Memory, condition and colour of a product, read from the text by rules (no AI).

An empty string means "not stated". Contradictory signals also give an empty string:
an unknown value keeps a price out of comparisons, a wrong one would corrupt them.
"""

from __future__ import annotations

import re
from typing import Iterable

from .normalize import product_key, translit

VERSION = "1"  # raise it after changing the rules: stored offers are then recalculated

NEW, USED = "new", "used"
CONDITION_NAMES = {NEW: "yangi", USED: "ishlatilgan", "": "holati noma'lum"}

_SIZE_RE = re.compile(r"(\d+)(gb|tb)")
_BARE_SIZES = {"32", "64", "128", "256", "512", "1024"}


def storage_of(name: str) -> str:
    """'iPhone 13 Pro 128 GB' -> '128gb'; '8/256GB' -> '256gb'; '128/256GB' -> '' (two variants)."""
    tokens = product_key(name).split()
    sizes = {token for token in tokens
             if (match := _SIZE_RE.fullmatch(token)) and (match[2] == "tb" or int(match[1]) >= 32)}
    if len(sizes) != 1 or any(token in _BARE_SIZES for token in tokens):
        return ""
    size = sizes.pop()
    return "1tb" if size == "1024gb" else size


def _plain(text: str) -> str:
    text = translit(text.lower())
    return re.sub(r"['’‘`ʻʼ´]", "", text)


_BATTERY_LINE = re.compile(r"🔋|🪫|batar|akb\b|akkum|akum|yomkost|emkost|sigim|battery")
_PERCENT = re.compile(r"(?<!\d)(\d{2,3})\s*%")
_USED = re.compile(
    r"\bb\s?/\s?u\b|\bbu telefon ishlatilgan|ishlatilgan|ispolzovan|\bused\b|yangidek|kak nov|\b\d+\s*-?\s*(?:marta\s+)?(?:sikl|tsikl)"
    r"|🛠\s*(?:ideal|a?lo|yaxshi|xoroshiy)|ideal\s+(?:[hx]olat|sostoyan)|[hx]olati\s*[:\-–]?\s*(?:nok\s+)?(?:ideal|yaxshi|alo|zor)"
    r"|sostoyanie\s*[:\-–]?\s*(?:ideal|xorosh|otlich)")
_NEW = re.compile(
    r"yap-?\s?yangi|(?:[hx]olati|sostoyanie)\s*[:\-–]?\s*(?:yangi\b|nov)|yangi\s+(?:[hx]olat|telefon|zapechat|ochilmagan)"
    r"|zapech?at|zapakovan|ochilmagan|plomba|\bplyonkada|ne\s?aktiv|aktiv(?:atsiya)?\s*qilinmagan|aktivlanmagan|brand new"
    r"|\bnov(?:iy|aya|ie|oe)\b(?!\s+(?:tsen|akk?um|batar|ekran|displ|tovar|post|kollekts))")


def condition_of(text: str) -> str:
    plain = _plain(text)
    for line in plain.splitlines():
        # A worn battery settles it: "ochilmagan" then means "never repaired".
        if _BATTERY_LINE.search(line) and any(40 <= int(value) < 100 for value in _PERCENT.findall(line)):
            return USED
    used = bool(_USED.search(plain))
    new = bool(_NEW.search(plain))
    if used == new:
        return ""
    return USED if used else NEW


def parse_condition(value: str) -> str:
    """A cell or form value written by the owner. Raises ``ValueError`` when it is not clear."""
    plain = _plain(value).strip()
    if not plain:
        return ""
    if plain in ("new", "yangi") or plain.startswith("nov"):
        return NEW
    if plain in ("used", "bu", "b/u", "ishlatilgan", "eski"):
        return USED
    raise ValueError


_COLORS = (
    ("natural titan", r"natural(?:\s+titan\w*)?"), ("desert titan", r"desert(?:\s+titan\w*)?"),
    ("qora", r"qora|black|cho?rniy|chern\w+|midnight(?!\s+(?:gr[ae]y|green|blue))"),
    ("oq", r"\boq\b|white|bel\w{1,2}\b|starlight"),
    ("kulrang", r"kulrang|gr[ae]y|seri\w|graphite|grafit"), ("kumush", r"kumush\w*|silver|serebr\w*"),
    ("tilla", r"tilla\w*|oltin\w*|gold|zolot\w*"), ("ko'k", r"\bkok\b|blue|sin\w{1,2}\b|goluboy|moviy|havorang"),
    ("yashil", r"yashil|green|zelyon\w*|zelen\w*"), ("qizil", r"qizil|\bred\b|krasn\w*|burgundy|bordo\w*"),
    ("binafsha", r"binafsha|purple|violet|fiolet\w*|siren\w*"), ("pushti", r"pushti|pink|roz\w{2,}"),
    ("sariq", r"sariq|yellow|jelt\w*|jyolt\w*"), ("to'q sariq", r"orange|oranj\w*"),
)
_COLOR_LINE = re.compile(r"🎨|\brang|\btsvet|\bcolou?r")


def color_of(text: str) -> str:
    """Only from lines that are about colour; several colours are joined with a comma."""
    lines = [line for line in _plain(text).splitlines() if _COLOR_LINE.search(line)]
    return colors_in(" ".join(lines))


def colors_in(text: str) -> str:
    plain = _plain(text)
    return ", ".join(name for name, pattern in _COLORS if re.search(pattern, plain))[:100]


# --- which attributes must be known before prices may be compared ---------------------

_PHONE_LIKE = re.compile(r"smartfon|telefon|planshet|iphone|ipad|noutbuk|laptop|macbook|kompyuter")
STORAGE, CONDITION = "storage", "condition"


def required_attributes(category: str, key: str) -> tuple[str, ...]:
    """Phones, tablets and computers need memory and condition, everything else the condition."""
    return (STORAGE, CONDITION) if _PHONE_LIKE.search(f"{_plain(category)} {key}") else (CONDITION,)


def missing_attributes(category: str, key: str, storage: str, condition: str) -> list[str]:
    have = {STORAGE: storage, CONDITION: condition}
    return [name for name in required_attributes(category, key) if not have[name]]


def names(attributes: Iterable[str]) -> str:
    return ", ".join({STORAGE: "xotira", CONDITION: "holat"}[item] for item in attributes)
