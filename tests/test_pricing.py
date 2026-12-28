"""The price board: what to charge next to the cheapest competitor."""

from __future__ import annotations

from datetime import timedelta

import pytest

from analyst.db import OwnPrice, ProductMatch
from analyst.pricing import undercut

from .conftest import NOW
from .test_web_market import IPHONE, open_site, usd


@pytest.fixture
def site(world):
    return open_site(world)


def board(site, **params) -> dict[str, list]:
    return {group["status"]: group["items"] for group in site.get("/api/pricing", params=params).json()["groups"]}


def sell(world, *prices, **values):
    source = world.source("A", "a_shop", cid=1)
    for i, price in enumerate(prices, 1):
        world.post(source, i, offers=[usd(price, **values)])


@pytest.mark.parametrize("low, currency, expected", [
    (375, "USD", 370), (499, "USD", 495), (376, "USD", 375), (40, "USD", 39.5), (9_000_000, "UZS", 8_990_000),
    (4_837_123.4, "UZS", 4_830_000), (45_000, "UZS", 44_900), (30_000, "RUB", 29_900), (3, "USD", 2.95)])
def test_the_suggestion_is_a_round_price_just_below(low, currency, expected):
    assert undercut(low, currency) == pytest.approx(expected) and undercut(low, currency) < low


def test_a_competitor_is_cheaper(world, site):
    world.own_product(IPHONE, 399, matched=IPHONE, currency="USD", cost=350)
    sell(world, 425, 375, 405)
    row = board(site)["expensive"][0]
    assert row["advice"] == {"status": "expensive", "gap": 24, "cheaper_count": 1, "suggested": 370, "loss": False,
                             "suggested_profit": 20}
    assert [item["converted"] for item in row["prices"]] == [375, 405, 425] and row["profit"] == 49


def test_an_equal_price_is_not_the_cheapest(world, site):
    world.own_product(IPHONE, 375, matched=IPHONE, currency="USD")
    sell(world, 375)
    advice = board(site)["expensive"][0]["advice"]
    assert (advice["gap"], advice["cheaper_count"], advice["suggested"]) == (0, 0, 370)


def test_never_suggests_selling_at_a_loss(world, site):
    world.own_product(IPHONE, 399, matched=IPHONE, currency="USD", cost=372)
    sell(world, 375)
    advice = board(site)["expensive"][0]["advice"]
    assert advice["loss"] and advice["suggested"] is None and advice["suggested_profit"] is None


@pytest.mark.parametrize("ours, suggested", [(479, 495), (495, None), (497, None)])
def test_the_cheapest_seller_learns_how_far_the_price_can_rise(world, site, ours, suggested):
    world.own_product(IPHONE, ours, matched=IPHONE, currency="USD")
    sell(world, 499)
    assert board(site)["cheapest"][0]["advice"]["suggested"] == suggested


def test_prices_in_another_condition_or_stale_never_make_a_suggestion(world, site):
    world.own_product(IPHONE, 399, matched=IPHONE, currency="USD", condition="new")
    sell(world, 300)
    row = board(site)["none"][0]
    assert row["advice"] is None and row["skipped"]["price"] == 300 and "holat boshqa" in row["skipped"]["reasons"]


def test_missing_condition_is_one_click(world, site):
    product = world.own_product(IPHONE, 399, matched=IPHONE, currency="USD", condition="")
    sell(world, 375)
    row = board(site)["question"][0]
    assert row["product"]["missing"] == ["condition"] and row["found"] == 1 and row["advice"] is None
    assert site.patch(f"/api/products/{product}", json={"condition": "used"}).status_code == 200
    assert board(site)["expensive"][0]["advice"]["suggested"] == 370


def test_pair_questions_and_a_wrong_answer_can_be_corrected(world, site):
    product = world.own_product(IPHONE, 399, matched=IPHONE, confirmed=False, currency="USD")
    sell(world, 375)
    pair = board(site)["question"][0]["pending"][0]
    assert pair["name"] == IPHONE and pair["url"]
    site.post(f"/api/review/matches/{pair['id']}", json={"decision": "different"})
    row = board(site)["none"][0]
    assert row["rejected"][0]["id"] == pair["id"] and row["product"]["id"] == product
    site.post(f"/api/review/matches/{pair['id']}", json={"decision": "same"})
    assert board(site)["expensive"] and not board(site)["none"]


def test_changing_the_price_keeps_everything_else(world, site):
    product = world.own_product(IPHONE, 399, matched=IPHONE, currency="USD", cost=300, color="qora", category="")
    sell(world, 375)
    url = f"/api/products/{product}"
    changed = site.patch(url, json={"price": "370"}).json()
    assert (changed["price"], changed["cost"], changed["color"], changed["condition"]) == (370, 300, "qora", "used")
    assert board(site)["cheapest"][0]["product"]["id"] == product
    assert site.patch(url, json={"cost": "320"}).json()["price"] == 370
    assert site.patch(url, json={"cost": ""}).json()["cost"] is None
    for wrong in ({"price": ""}, {"price": "arzon"}, {"price": "-5"}, {"price": "4 000 000 so'm"}, {"condition": "x"}):
        assert site.patch(url, json=wrong).status_code == 422
    assert site.patch("/api/products/999", json={"price": "1"}).status_code == 404
    with world.db.session() as session:
        assert [row.price for row in session.query(OwnPrice)] == [370]
        assert session.query(ProductMatch).one().confirmed
    site.post(f"{url}/archive", json={"archived": True})
    assert site.patch(url, json={"price": "360"}).status_code == 409


def test_search_and_one_product(world, site):
    product = world.own_product(IPHONE, 399, matched=IPHONE, currency="USD")
    world.own_product("Galaxy A55 128GB", 300, currency="USD")
    sell(world, 375)
    assert board(site)["none"][0]["product"]["name"] == "Galaxy A55 128GB"
    assert not board(site, q="iphone 13")["none"]
    assert site.get(f"/api/pricing/{product}").json()["advice"]["suggested"] == 370
    assert site.get("/api/pricing/999").status_code == 404


def test_competitor_offers(world, site):
    product = world.own_product(IPHONE, 399, matched=IPHONE, currency="USD")
    shop, ours = world.source("A", "a_shop", cid=1), world.source("Biz", "biz", own=True, cid=2)
    world.post(shop, 1, offers=[usd(375)], when=NOW - timedelta(days=2))
    world.post(shop, 2, offers=[usd(375)], when=NOW - timedelta(days=1))
    world.post(shop, 3, offers=[usd(500, name="Redmi 13 128GB", condition="new")])
    world.post(shop, 4, offers=[usd(10, name="Eski")], when=NOW - timedelta(days=31))
    world.post(shop, 5, offers=[usd(200, name="Tekshirilmagan", verified=False)])
    world.post(ours, 1, offers=[usd(390)])
    data = site.get("/api/offers").json()
    assert [(item["name"], item["price"]) for item in data["items"]] == [("Redmi 13 128GB", 500), (IPHONE, 375)]
    assert data["items"][0]["own"] is None and data["items"][1]["own"]["id"] == product
    assert data["items"][1]["url"].endswith("/2")  # the newest of the reposts
    assert site.get("/api/offers", params={"q": "redmi"}).json()["total"] == 1
    assert site.get("/api/offers", params={"condition": "used"}).json()["total"] == 1
