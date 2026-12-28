from __future__ import annotations

import pytest

from analyst.extract import verify_offer, worth_extracting
from analyst.normalize import (
    amount_in_text, canonical_key, find_prices, format_money, numbers_in_text, parse_price, product_key,
)

from .fixtures_posts import POSTS


@pytest.mark.parametrize("text, amount, currency, is_from", [
    ("1 200 000 so'm", 1_200_000, "UZS", False),
    ("1.2 mln", 1_200_000, None, False),
    ("1,2 млн сум", 1_200_000, "UZS", False),
    ("990 000 сум", 990_000, "UZS", False),
    ("12 000 000 UZS", 12_000_000, "UZS", False),
    ("$120", 120, "USD", False),
    ("120$", 120, "USD", False),
    ("$1,299.99", 1299.99, "USD", False),
    ("100 у.е.", 100, "USD", False),
    ("от 450 000", 450_000, None, True),
    ("450 000 so'mdan boshlab", 450_000, "UZS", True),
    ("1.200.000 som", 1_200_000, "UZS", False),
    ("1\u00a0200\u00a0000 so‘m", 1_200_000, "UZS", False),
    ("5 000 руб", 5_000, "RUB", False),
])
def test_price_formats(text, amount, currency, is_from):
    price = parse_price(text)
    assert (price.amount, price.currency, price.is_from) == (amount, currency, is_from)


@pytest.mark.parametrize("text, name, amount, currency, is_from", POSTS)
def test_real_posts_verify_from_quoted_fragment(text, name, amount, currency, is_from):
    price = find_prices(text)[0]
    assert (price.amount, price.is_from) == (amount, is_from)
    offer = verify_offer(
        {"name": name, "price": amount, "price_text": "", "price_from": is_from, "old_price": None,
         "currency": currency, "discount_percent": None}, text)
    assert offer["verified"] is True
    assert offer["price"] == amount
    assert worth_extracting(text)


def test_model_number_glued_to_price():
    text = "Redmi 13 990 000 so'm"
    assert amount_in_text(990_000, text, "Redmi 13")
    assert not amount_in_text(990_000, "Narxi 13 990 000 so'm", "Samsung A55")
    assert 450_000 not in numbers_in_text("Narxi 1 450 000 so'm")


def test_product_keys():
    assert product_key("Самсунг Галакси A55 128 ГБ") == product_key("Samsung Galaxy A55 128gb") == "samsung galaxy a55 128gb"
    assert product_key("Galaxy A55 8/128 GB") == "galaxy a55 8gb 128gb"
    assert product_key("Galaxy S24+") != product_key("Galaxy S24")


def test_canonical_key_never_merges_models():
    known = ["samsung galaxy a55 128gb"]
    assert canonical_key("galaxy samsung a55 128gb", known) == known[0]
    assert canonical_key("samsung galaxy a56 128gb", known) == "samsung galaxy a56 128gb"
    assert canonical_key("samsung galaxy a55 256gb", known) == "samsung galaxy a55 256gb"


@pytest.mark.parametrize("key, other", [
    ("iphone 13 pro max 128gb", "iphone 13 pro 128gb"), ("iphone 15 128gb", "iphone 15 pro 128gb"),
    ("galaxy s24 ultra", "galaxy s24 plus"), ("honor x9", "nokia x9"),
])
def test_variants_are_different_products(key, other):
    assert canonical_key(key, [other]) == key and canonical_key(other, [key]) == other


def test_small_typo_is_merged():
    assert canonical_key("samsung galaxi a55", ["samsung galaxy a55"]) == "samsung galaxy a55"


def test_format_money():
    assert format_money(1_290_000, "UZS") == "1 290 000 so'm"
    assert format_money(120, "USD") == "$120"


@pytest.mark.parametrize("text, expected", [
    ("Hammaga xayrli tong! 😊", False),
    ("", False),
    ("Bog'lanish: +998 90 123 45 67, @shop https://t.me/shop/55, 09:00", False),
    ("Скидки на всё!", True),
    ("Yangi iPhone 15 keldi", True),
])
def test_prefilter(text, expected):
    assert worth_extracting(text) is expected
