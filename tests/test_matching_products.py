from __future__ import annotations

import io
import json

import pytest
from openpyxl import Workbook
from sqlalchemy import select

from analyst.db import OwnPrice, OwnProduct, ProductMatch
from analyst.matching import similarity
from analyst.normalize import product_key
from analyst.products import ImportFailed, import_products, search

from .conftest import NOW


def matches(world) -> list[ProductMatch]:
    with world.db.session() as session:
        return list(session.scalars(select(ProductMatch).order_by(ProductMatch.id)))


def test_conflicting_models_never_match():
    a55, a35 = product_key("Samsung Galaxy A55 128GB"), product_key("Samsung Galaxy A35 128GB")
    assert similarity(a55, a35) < 55 and similarity(a55, a55) == 100


def test_pro_and_pro_max_never_match():
    assert similarity(product_key("iPhone 13 Pro 128GB"), product_key("iPhone 13 Pro Max 128GB")) < 55


async def test_sure_match_needs_no_claude_but_is_not_confirmed(world):
    world.own_product("Samsung Galaxy A55 128GB", 1)
    world.post(world.source(), 1, offers=[{"name": "Galaxy A55 128 GB Samsung", "price": 1}])
    assert await world.service.match() == 1
    assert world.llm.calls == [] and matches(world)[0].confirmed is False


async def test_unclear_pairs_use_one_call_per_day_and_rejections_are_remembered(world):
    world.own_product("Samsung Galaxy A55 128GB", 1)
    source = world.source()
    world.post(source, 1, offers=[{"name": "Samsung A55", "price": 1}])
    world.llm.replies = [{"pairs": [{"id": 1, "same": True, "confidence": 0.8}]}]
    assert await world.service.match() == 1
    assert len(json.loads(world.llm.calls[0].user)["pairs"]) == 1
    world.post(source, 2, offers=[{"name": "Samsung Galaxy A55 telefon", "price": 1}])
    await world.service.match()
    assert len(world.llm.calls) == 1
    world.clock.advance(days=1)
    await world.service.match()  # the default reply says "not the same"
    world.clock.advance(days=1)
    await world.service.match()
    assert len(world.llm.calls) == 2
    assert [m.rejected for m in matches(world)] == [False, True]


def xlsx(rows) -> bytes:
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def test_excel_import_and_price_history(world):
    header = ["name", "category", "price", "currency", "url"]
    with world.db.session() as session:
        result = import_products(session, "a.xlsx", xlsx([header, ["Galaxy A55", "smartfon", 1_390_000, "UZS", None],
                                                          ["Choy", "ichimlik", "25 000 so'm", None, None], [None, "x", 5, None, None],
                                                          ["Xato", None, "arzon", None, None]]), NOW)
        assert (result.added, result.updated, len(result.skipped)) == (2, 0, 2)
        result = import_products(session, "a.xlsx", xlsx([header, ["Galaxy A55", "", 1_290_000, "UZS", ""]]), NOW)
        assert (result.added, result.updated) == (0, 1)
        assert [p.price for p in session.scalars(select(OwnPrice).order_by(OwnPrice.id))] == [1_390_000, 25_000, 1_290_000]
        assert session.scalar(select(OwnProduct.category).where(OwnProduct.name == "Galaxy A55")) == "smartfon"


@pytest.mark.parametrize("content", [
    "name;category;price;currency\nЧой;ichimlik;25000;сум\nAirPods;naushnik;120;$\n".encode("utf-8-sig"),
    "название,категория,цена\nЧой,ichimlik,25 000 сум\nAirPods,naushnik,$120\n".encode("cp1251"),
])
def test_csv_import(world, content):
    with world.db.session() as session:
        import_products(session, "a.CSV", content, NOW)
        rows = [(p.name, p.price, p.currency) for p in session.scalars(select(OwnProduct).order_by(OwnProduct.id))]
    assert rows == [("Чой", 25_000, "UZS"), ("AirPods", 120, "USD")]


@pytest.mark.parametrize("name, content", [("a.pdf", b"x"), ("a.xlsx", b"junk"), ("a.csv", b""), ("a.csv", b"foo,bar\n1,2")])
def test_bad_files(world, name, content):
    with world.db.session() as session, pytest.raises(ImportFailed):
        import_products(session, name, content, NOW)


def test_search_respects_model_numbers():
    items = [(product_key(n), n) for n in ("Samsung Galaxy A55 128GB", "Samsung Galaxy A35", "Redmi 13")]
    assert search(items, "самсунг a55") == ["Samsung Galaxy A55 128GB"]
