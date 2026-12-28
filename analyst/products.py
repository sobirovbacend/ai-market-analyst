"""Import of our own products from Excel or CSV."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePath
from typing import Any, Iterable, Optional

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from .attributes import CONDITION_NAMES, colors_in, missing_attributes, names, parse_condition, storage_of
from .db import OwnPrice, OwnProduct, ProductMatch
from .normalize import parse_price, product_key

MAX_ROWS = 20_000
MAX_UNPACKED = 100 * 1024 * 1024
CURRENCIES = ("UZS", "USD", "RUB")
_HEADERS = {
    "name": "name", "nomi": "name", "mahsulot": "name", "название": "name", "наименование": "name",
    "category": "category", "kategoriya": "category", "категория": "category",
    "price": "price", "narx": "price", "narxi": "price", "цена": "price",
    "currency": "currency", "valyuta": "currency", "валюта": "currency",
    "url": "url", "havola": "url", "ссылка": "url",
    "nom": "name", "mahsulot nomi": "name", "model": "model", "модель": "model",
    "storage": "storage", "xotira": "storage", "память": "storage",
    "condition": "condition", "holat": "condition", "holati": "condition", "состояние": "condition",
    "color": "color", "rang": "color", "rangi": "color", "цвет": "color",
    "cost": "cost", "tannarx": "cost", "себестоимость": "cost",
}


class ImportFailed(Exception):
    """``str(exc)`` is Uzbek text for the owner."""


@dataclass
class ImportResult:
    added: int = 0
    updated: int = 0
    skipped: list[str] = field(default_factory=list)


def _rows(filename: str, content: bytes) -> list[list[Any]]:
    suffix = PurePath(filename).suffix.lower()
    if suffix == ".xlsx":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
                    raise ValueError("too large")
            book = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
            rows = [list(row) for row in book.worksheets[0].iter_rows(values_only=True, max_row=MAX_ROWS)]
            book.close()
            return rows
        except Exception:
            raise ImportFailed("Excel faylni o'qib bo'lmadi. Fayl .xlsx formatida ekanini tekshiring.") from None
    if suffix == ".csv":
        for encoding in ("utf-8-sig", "cp1251"):
            try:
                text = content.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ImportFailed("CSV fayl kodirovkasi noma'lum. UTF-8 qilib saqlang.")
        first = text.splitlines()[0] if text.strip() else ""
        delimiter = max(";,\t", key=first.count)
        return [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)][:MAX_ROWS]
    raise ImportFailed("Faqat .xlsx yoki .csv fayl qabul qilinadi.")


def _price(value: Any) -> tuple[Optional[float], Optional[str]]:
    if isinstance(value, bool) or value is None or str(value).strip() == "":
        return None, None
    if isinstance(value, (int, float)):
        return float(value), None
    parsed = None if str(value).strip()[0] in "-−" else parse_price(str(value))
    if parsed is None:
        raise ValueError
    return parsed.amount, parsed.currency


def parse_currency(value: Any) -> Optional[str]:
    text = str(value or "").strip().upper()
    if not text:
        return None
    if text in CURRENCIES:
        return text
    parsed = parse_price(f"1 {text}")
    return parsed.currency if parsed else None


@dataclass
class ProductData:
    """One checked product, from a file row or the website form."""

    name: str = ""
    key: str = ""
    category: str = ""
    price: Optional[float] = None
    currency: str = ""
    storage: str = ""
    condition: str = ""
    color: str = ""
    cost: Optional[float] = None
    url: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _text(raw: dict[str, Any], key: str, limit: int) -> str:
    value = raw.get(key)
    if isinstance(value, float) and value.is_integer():
        value = int(value)  # Excel stores 256 as 256.0
    return " ".join(str(value if value is not None else "").split())[:limit]


def _compose_name(raw: dict[str, Any], errors: list[str]) -> str:
    """The name must carry model and memory: products are matched by it."""
    name, model, storage = _text(raw, "name", 200), _text(raw, "model", 100), _text(raw, "storage", 20)
    if storage.isdigit():
        storage += "GB"
    if model and not set(product_key(model).split()) <= set(product_key(name).split()):
        name = f"{name} {model}".strip()
    if storage:
        wanted = storage_of(storage)
        if not wanted:
            errors.append("xotira noto'g'ri (masalan: 256GB)")
        elif not storage_of(name):
            name = f"{name} {storage}".strip()
        elif storage_of(name) != wanted:
            errors.append("nomdagi va xotira ustunidagi hajm har xil")
    return name


def check_product(raw: dict[str, Any]) -> ProductData:
    data = ProductData()
    errors, warnings = data.errors, data.warnings
    data.name = _compose_name(raw, errors) if _text(raw, "name", 200) or _text(raw, "model", 100) else ""
    data.key = product_key(data.name)
    if not data.key:
        errors.append("nomi yo'q")
    data.category = _text(raw, "category", 100)
    found = None
    try:
        data.price, found = _price(raw.get("price"))
        if data.price is None:
            errors.append("narx yo'q")
        elif not 0 < data.price < 1e13:
            raise ValueError
    except ValueError:
        errors.append("narx noto'g'ri")
        data.price = None
    written = _text(raw, "currency", 20)
    data.currency = parse_currency(written) or ""
    if written and not data.currency:
        errors.append("valyuta noto'g'ri (UZS, USD yoki RUB)")
    elif not written:
        # The same rule as for competitors: a bare 399 could be dollars, so it is not guessed.
        data.currency = found or ("UZS" if data.price and data.price >= 10_000 else "")
        if not data.currency and data.price:
            errors.append("valyuta yo'q (UZS, USD yoki RUB)")
    elif found and found != data.currency:
        errors.append("narxdagi va valyuta ustunidagi valyuta har xil")
    data.storage = storage_of(data.name)
    try:
        data.condition = parse_condition(_text(raw, "condition", 50))
    except ValueError:
        errors.append("holat noto'g'ri (yangi yoki ishlatilgan)")
    color = _text(raw, "color", 100)
    data.color = colors_in(color) or color.lower()
    try:
        data.cost, cost_currency = _price(raw.get("cost"))
        if data.cost is not None and data.cost <= 0 or cost_currency and cost_currency != data.currency:
            raise ValueError
    except ValueError:
        errors.append("tannarx noto'g'ri (narx bilan bir valyutada bo'lsin)")
        data.cost = None
    data.url = _text(raw, "url", 500)
    if data.url and not re.match(r"https?://", data.url, re.I):
        warnings.append("havola http bilan boshlanmaydi, saqlanmaydi")
        data.url = ""
    return data


def add_completeness_warning(data: ProductData) -> None:
    missing = missing_attributes(data.category, data.key, data.storage, data.condition)
    if data.key and missing:
        data.warnings.append(f"{names(missing)} ko'rsatilmagan: narxi solishtirilmaydi")


def find_existing(session: Session, data: ProductData) -> Optional[OwnProduct]:
    same = session.scalars(select(OwnProduct).where(OwnProduct.product_key == data.key).order_by(OwnProduct.id)).all()
    exact = next((item for item in same if item.condition == data.condition), None)
    if exact or not same:
        return exact
    if not data.condition:  # an old file without this column updates the only variant
        return same[0] if len(same) == 1 else None
    return next((item for item in same if not item.condition), None)


def save_product(session: Session, data: ProductData, now: datetime, product: Optional[OwnProduct] = None) -> OwnProduct:
    """Create or update. A price change is added to the history."""
    if product is None:
        product = OwnProduct(product_key=data.key, currency=data.currency, updated_at=now, archived=False)
        session.add(product)
    changed = (product.price, product.currency) != (data.price, data.currency)
    if product.product_key != data.key:
        product.product_key = data.key
        # Another model now: what was confirmed for the old name has to be confirmed again.
        for match in session.scalars(select(ProductMatch).where(ProductMatch.own_product_id == product.id)):
            match.confirmed, match.rejected, match.decided_at, match.asked_at = False, False, None, None
    product.name, product.price, product.currency = data.name, data.price, data.currency
    product.category, product.storage, product.condition = data.category, data.storage, data.condition
    product.color, product.cost, product.url = data.color, data.cost, data.url
    product.archived, product.updated_at = False, now
    session.flush()
    if changed and data.price is not None:
        session.add(OwnPrice(own_product_id=product.id, price=data.price, currency=data.currency, since=now))
    return product


@dataclass
class PlanRow:
    line: int
    data: ProductData
    action: str  # add / update / same / error
    changes: list[str] = field(default_factory=list)
    product: Optional[OwnProduct] = None


_FIELDS = (("price", "narx"), ("currency", "valyuta"), ("name", "nomi"), ("category", "kategoriya"),
           ("storage", "xotira"), ("condition", "holat"), ("color", "rang"), ("cost", "tannarx"), ("url", "havola"))


def _show(name: str, value: Any) -> str:
    if name == "condition":
        return CONDITION_NAMES[value]
    return f"{value:,.2f}".rstrip("0").rstrip(".").replace(",", " ") if isinstance(value, float) else str(value or "yo'q")


def plan_import(session: Session, filename: str, content: bytes) -> list[PlanRow]:
    """What an import would do, without changing anything."""
    rows = [(number, row) for number, row in enumerate(_rows(filename, content), 1)
            if any(cell not in (None, "") for cell in row)]
    if not rows:
        raise ImportFailed("Fayl bo'sh.")
    columns = [_HEADERS.get(" ".join(str(cell or "").lower().split())) for cell in rows[0][1]]
    if not {"name", "model"} & set(columns) or "price" not in columns:
        raise ImportFailed("Birinchi qatorda ustun nomlari bo'lishi kerak: "
                           "nomi, kategoriya, narx, valyuta, xotira, holat, rang, tannarx, havola.")
    plan: list[PlanRow] = []
    seen: dict[tuple[str, str], int] = {}
    for number, row in rows[1:]:
        raw = {column: cell for column, cell in zip(columns, row) if column}
        data = check_product(raw)
        existing = find_existing(session, data) if data.key else None
        if existing:  # empty cells and missing columns keep what is already known
            for name in ("category", "color", "url", "condition", "cost"):
                if not getattr(data, name):
                    setattr(data, name, getattr(existing, name))
        if not data.category:
            data.errors.append("kategoriya yo'q")
        identity = (data.key, data.condition)
        if data.key and identity in seen:
            data.errors.append(f"{seen[identity]}-qatorda ham bor")
        seen.setdefault(identity, number)
        add_completeness_warning(data)
        changes = []
        if existing:
            changes = [f"{label}: {_show(name, getattr(existing, name))} → {_show(name, getattr(data, name))}"
                       for name, label in _FIELDS if getattr(existing, name) != getattr(data, name)]
            if existing.archived:
                changes.append("arxivdan qaytadi")
        action = "error" if data.errors else "add" if existing is None else "update" if changes else "same"
        plan.append(PlanRow(number, data, action, changes, existing))
    return plan


def import_products(session: Session, filename: str, content: bytes, now: datetime) -> ImportResult:
    result = ImportResult()
    for row in plan_import(session, filename, content):
        if row.action == "error":
            result.skipped.append(f"{row.line}-qator: {', '.join(row.data.errors)}")
            continue
        if row.action != "same":
            save_product(session, row.data, now, row.product)
        if row.action == "add":
            result.added += 1
        else:
            result.updated += 1
    return result


def search(items: Iterable[tuple[str, Any]], query: str, limit: int = 5) -> list[Any]:
    """Best fuzzy matches of ``query`` among (product_key, value) pairs."""
    from rapidfuzz import fuzz

    from .normalize import digit_tokens

    key = product_key(query)
    digits = digit_tokens(key)
    scored = []
    for item_key, value in items:
        if digits and not all(any(token in own for own in item_key.split()) for token in digits):
            continue
        score = fuzz.token_set_ratio(key, item_key)
        if score >= 60:
            scored.append((score, item_key, value))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [value for _, _, value in scored[:limit]]
