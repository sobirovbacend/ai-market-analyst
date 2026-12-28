"""One test per accuracy rule (section 5 of the specification), plus migration and rates."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import select

from analyst.analytics import data_quality, product_detail
from analyst.attributes import color_of, condition_of, missing_attributes, storage_of
from analyst.db import Alert, Base, Database, ExchangeRate, Offer, OwnProduct, PriceReview, ProductMatch, set_state
from analyst.detect import detect_offers
from analyst.matching import decide_match
from analyst.normalize import product_key
from analyst.quality import CONFIRMED, REJECTED, REVIEW, Market, assess, refresh, review_price
from analyst.rates import Rates, parse_rate, update_rates
from analyst.reports import comparison

from .conftest import NOW

IPHONE = "iPhone 13 Pro 128GB"
USED_POST = "📱 {name}\n🛠 Идеал\n🔋 79%\n🎨 Black\n💰 {price}$"


def usd(price: float, name: str = IPHONE, **values):
    return {"name": name, "price": price, "currency": "USD"} | values


def own(world, price: float = 400, **values) -> int:
    return world.own_product(IPHONE, price, matched=IPHONE, **({"currency": "USD"} | values))


def listings(world, product_id: int):
    with world.db.session() as session:
        market = Market(session, world.settings, world.clock())
        product = session.get(OwnProduct, product_id)
        items = market.listings(product)
        return items, market.summary(product, items), market.trend(product, items)


def reasons(world, product_id: int) -> list[str]:
    return [reason for item in listings(world, product_id)[0] for reason in item.reasons]


# --- attributes ---------------------------------------------------------------------------


@pytest.mark.parametrize("text, expected", [
    ("🛠 Идеал LL/A\n🔋 79%", "used"), ("iPhone 14 Pro Ochilmagan\n🔋 88% Yomkist", "used"),
    ("🔋 100% 9 Sikl", "used"), ("holati yangidek", "used"), ("телефон б/у", "used"), ("🛠 xolati nok ideal", "used"),
    ("Yap-yangi, plomba", "new"), ("Новый, запечатан", "new"), ("aktivlanmagan iPhone", "new"),
    ("🔋 100%", ""), ("Yangi narx: 100$", ""), ("новая цена 100$", ""), ("Chegirma 20%", ""), ("Yengi karobka", ""),
    ("Yangi telefon va б/у telefonlar", ""),
])
def test_condition(text, expected):
    assert condition_of(text) == expected


@pytest.mark.parametrize("name, expected", [
    ("iPhone 13 Pro 128 Gb", "128gb"), ("Redmi 13 8/256GB", "256gb"), ("iPhone 15 1TB", "1tb"), ("iPhone 13", ""),
    ("iPhone 13 128/256GB", ""), ("iPhone 128GB 256GB", ""), ("Redmi 8GB", "")])
def test_storage(name, expected):
    assert storage_of(name) == expected


def test_color_is_read_only_from_a_colour_line():
    assert color_of("🎨 Natural Titanium 🩶") == "natural titan" and color_of("Rangi: qora") == "qora"
    assert color_of("Black Friday chegirma") == ""


def test_required_attributes_depend_on_the_category():
    assert missing_attributes("smartfon", "x", "", "") == ["storage", "condition"]
    assert missing_attributes("naushnik", "airpods pro", "", "") == ["condition"]


# --- 5.1 like with like --------------------------------------------------------------------------


@pytest.mark.parametrize("offer, reason", [
    ({"condition": "new"}, "holat boshqa"), ({"condition": ""}, "e'londa holat yozilmagan"),
    ({"storage": "256gb"}, "xotira boshqa"), ({"storage": ""}, "e'londa xotira yozilmagan"),
    ({"price_from": True}, "«dan boshlab» narxi"), ({"in_stock": False}, "sotilgan")])
def test_different_goods_are_not_compared(world, offer, reason):
    product = own(world)
    post = world.post(world.source(), 1, offers=[usd(300) | offer])
    assert reasons(world, product) == [reason]
    with world.db.session() as session:
        detect_offers(session, world.settings, [post], NOW)
        assert not session.scalars(select(Alert).where(Alert.kind == "cheaper")).all()
        assert comparison(session, world.settings, NOW, True) == []


def test_our_product_without_a_condition_is_not_compared(world):
    product = own(world, condition="")
    world.post(world.source(), 1, offers=[usd(300)])
    assert reasons(world, product) == ["bizning mahsulotda ko'rsatilmagan: holat"]


def test_colour_does_not_prevent_a_comparison(world):
    product = own(world, color="qora")
    world.post(world.source(), 1, offers=[usd(390, color="oq")])
    assert listings(world, product)[0][0].used


def test_one_match_covers_new_and_used_variants(world):
    own(world)
    new = world.own_product(IPHONE, 600, condition="new", currency="USD")
    world.post(world.source(), 1, offers=[usd(550, condition="new")])
    assert listings(world, new)[0][0].used


# --- 5.2 currency ------------------------------------------------------------------------------------


def rate(world, day: date, value: float, currency: str = "USD") -> None:
    with world.db.session() as session:
        session.add(ExchangeRate(currency=currency, day=day, rate=value, rate_date=day))


def test_currency_uses_the_rate_of_the_post_day(world):
    product = own(world, 400)
    world.post(world.source(), 1, offers=[{"name": IPHONE, "price": 4_800_000}])
    rate(world, NOW.date() - timedelta(days=1), 10_000)
    assert reasons(world, product) == ["shu kun kursi yo'q"]  # yesterday's rate is not used silently
    rate(world, NOW.date(), 12_000)
    item = listings(world, product)[0][0]
    assert item.used and item.converted.amount == 400 and item.converted.rate == 12_000
    with world.db.session() as session:
        offer = session.get(Offer, item.offer.id)
        assert (offer.price, offer.currency) == (4_800_000, "UZS")  # the original is kept


async def test_rates_are_fetched_once_and_checked(world):
    own(world)
    world.post(world.source(), 1, offers=[{"name": IPHONE, "price": 4_800_000}])
    asked = []

    async def fetch(currency, day):
        asked.append((currency, day))
        return [{"Ccy": "USD", "Rate": "12118.67", "Nominal": "1", "Date": f"{day:%d.%m.%Y}"}]

    assert await update_rates(world.db, world.settings, NOW, fetch) == 1
    assert await update_rates(world.db, world.settings, NOW, fetch) == 0
    assert asked == [("USD", NOW.astimezone(world.settings.tz).date())]

    async def offline(currency, day):
        raise OSError

    with world.db.session() as session:
        session.delete(session.scalar(select(ExchangeRate)))
    assert await update_rates(world.db, world.settings, NOW, offline) == 0


@pytest.mark.parametrize("row", [
    {}, {"Ccy": "EUR", "Rate": "1", "Nominal": "1", "Date": "19.12.2026"},
    {"Ccy": "USD", "Rate": "0", "Nominal": "1", "Date": "19.12.2026"},
    {"Ccy": "USD", "Rate": "12000", "Nominal": "1", "Date": "19.11.2026"},
    {"Ccy": "USD", "Rate": "12000", "Nominal": "1", "Date": "21.12.2026"}])
def test_implausible_rates_are_refused(row):
    with pytest.raises(ValueError):
        parse_rate([row], "USD", date(2026, 12, 20))


# --- 5.3 suspicious prices --------------------------------------------------------------------------------


def status(world, offer_values: dict) -> tuple[str, str]:
    with world.db.session() as session:
        known = session.scalar(select(Offer.id).order_by(Offer.id.desc()).limit(1)) or 0
    source = world.source("Yangi", "yangi", cid=99)
    world.post(source, 900 + known, offers=[offer_values])
    with world.db.session() as session:
        offer = session.scalar(select(Offer).order_by(Offer.id.desc()).limit(1))
        assess(session, offer, world.settings)
        return offer.data_status, offer.review_reason


def usual(world, *prices: float) -> None:
    source = world.source()
    for index, price in enumerate(prices, 1):
        world.post(source, index, when=NOW - timedelta(days=index), offers=[usd(price)])


@pytest.mark.parametrize("price, expected", [(241, CONFIRMED), (240, REVIEW), (559, CONFIRMED), (560, REVIEW)])
def test_a_price_far_from_the_usual_one_waits_for_review(world, price, expected):
    usual(world, 380, 400, 420)
    assert status(world, usd(price))[0] == expected


def test_usual_price_needs_three_posts_of_the_same_condition(world):
    usual(world, 400, 400)
    assert status(world, usd(100))[0] == CONFIRMED


def test_new_is_not_judged_by_used_prices(world):
    usual(world, 400, 400, 400)
    assert status(world, usd(700, condition="new"))[0] == CONFIRMED


def test_our_own_price_reveals_a_suspicious_one_too(world):
    own(world, 400)
    assert status(world, usd(120)) == (REVIEW, "odatdagi narxdan 70% past")


@pytest.mark.parametrize("values", [{"verified": False}, {"confidence": 0.4}, {"verified": False, "currency": None}])
def test_unverified_prices_wait_for_review(world, values):
    assert status(world, usd(400) | values)[0] == REVIEW


def test_a_price_under_review_is_not_used_anywhere(world):
    product = own(world, 400)
    world.post(world.source(), 1, offers=[usd(300, data_status=REVIEW)])
    items, summary, _ = listings(world, product)
    assert items[0].reasons == ["narx tekshirilmoqda"] and summary.count == 0
    with world.db.session() as session:
        assert comparison(session, world.settings, NOW, True) == []


async def test_extraction_applies_the_rules(world):
    own(world, 400)
    text = USED_POST.format(name=IPHONE, price=90)
    source = world.source()
    post = world.post(source, 1, text=text)
    from analyst.db import Post
    with world.db.session() as session:
        session.get(Post, post).queued = True
    reply = {"name": IPHONE, "category": "smartfon", "price": 90, "price_text": "90$", "currency": "USD", "confidence": 0.9}
    world.llm.replies = [{"posts": [{"id": 1, "offers": [reply]}]}]
    await world.service.extract()
    with world.db.session() as session:
        offer = session.scalar(select(Offer))
        assert (offer.storage, offer.condition, offer.color, offer.data_status) == ("128gb", "used", "qora", REVIEW)
        assert not session.scalars(select(Alert).where(Alert.kind.in_(["cheaper", "new_product"]))).all()


# --- 5.4, 5.5 old and scarce data ----------------------------------------------------------------------------


@pytest.mark.parametrize("days, used", [(14, True), (15, False)])
def test_old_prices_leave_the_market_but_stay_in_the_history(world, days, used):
    product = own(world)
    world.post(world.source(), 1, when=NOW - timedelta(days=days), offers=[usd(390)])
    items, summary, _ = listings(world, product)
    assert items[0].used is used and summary.count == int(used)


def test_market_needs_three_prices_from_two_competitors(world):
    product = own(world, 400)
    first, second = world.source(), world.source("B", "b", cid=2)
    world.post(first, 1, offers=[usd(380)])
    world.post(first, 2, offers=[usd(390)])
    world.post(first, 3, offers=[usd(410)])
    _, summary, _ = listings(world, product)
    assert summary.count == 3 and not summary.enough and summary.median is None and summary.percent is None
    world.post(second, 1, offers=[usd(500)])
    _, summary, _ = listings(world, product)
    assert (summary.enough, summary.low, summary.median, summary.high) == (True, 380, 400, 500)
    assert summary.percent == 0


def test_a_repeated_post_counts_once(world):
    product = own(world)
    source = world.source()
    for index in range(3):
        world.post(source, index + 1, when=NOW - timedelta(days=index), offers=[usd(390, color="qora")])
    world.post(source, 9, offers=[usd(390, color="oq")])
    assert listings(world, product)[1].count == 2


def test_a_newer_price_replaces_the_old_one_for_new_goods(world):
    product = own(world, condition="new")
    source = world.source()
    world.post(source, 1, when=NOW - timedelta(days=2), offers=[usd(600, condition="new")])
    world.post(source, 2, offers=[usd(550, condition="new")])
    _, summary, _ = listings(world, product)
    assert (summary.count, summary.low) == (1, 550)


def test_prices_of_an_edited_post_are_replaced(world):
    product = own(world)
    post = world.post(world.source(), 1, offers=[usd(390)])
    from analyst.db import Post
    with world.db.session() as session:
        session.get(Post, post).content_hash = "edited"
    assert reasons(world, product) == ["post keyin o'zgartirilgan"]


def test_trend_needs_fourteen_days(world):
    product = own(world)
    source = world.source()
    for index, (days, price) in enumerate([(13, 400), (12, 400), (1, 360), (0, 360)], 1):
        world.post(source, index, when=NOW - timedelta(days=days), offers=[usd(price, color=str(index))])
    assert listings(world, product)[2] is None
    world.post(source, 9, when=NOW - timedelta(days=20), offers=[usd(400)])
    trend = listings(world, product)[2]
    assert trend.percent == -10 and trend.days == 20 and trend.count == 5


# --- 5.9 decisions of a person ----------------------------------------------------------------------------------


def decide(world, offer_id: int, decision: str, **values):
    with world.db.session() as session:
        offer = review_price(session, offer_id, decision, "admin", NOW, world.settings, **values)
        return offer.price, offer.data_status


def only_offer(world) -> int:
    with world.db.session() as session:
        return session.scalar(select(Offer.id).order_by(Offer.id.desc()).limit(1))


def test_review_decisions_win_and_can_be_undone(world):
    product = own(world, 400)
    status(world, usd(90))
    offer = only_offer(world)
    assert decide(world, offer, "correct") == (90, CONFIRMED)
    with world.db.session() as session:  # the automatic rule does not change it back
        assess(session, session.get(Offer, offer), world.settings)
        assert session.get(Offer, offer).data_status == CONFIRMED
    assert listings(world, product)[0][0].used
    assert decide(world, offer, "wrong") == (90, REJECTED)
    assert listings(world, product)[0] == []
    assert decide(world, offer, "fix", price=390, currency="USD") == (390, CONFIRMED)
    assert decide(world, offer, "undo") == (90, REVIEW)
    with world.db.session() as session:
        assert len(session.scalars(select(PriceReview)).all()) == 4


async def test_a_decision_is_kept_when_the_same_post_appears_again(world):
    own(world, 400)
    text = USED_POST.format(name=IPHONE, price=90)
    reply = {"name": IPHONE, "category": "smartfon", "price": 90, "price_text": "90$", "currency": "USD", "confidence": 0.9}
    world.llm.replies = [{"posts": [{"id": 1, "offers": [reply]}]}]
    from analyst.db import Post
    from analyst.normalize import content_hash
    source = world.source()
    for number in (1, 2):
        post = world.post(source, number, text=text)
        with world.db.session() as session:
            row = session.get(Post, post)
            row.queued, row.content_hash = True, content_hash(text)
        await world.service.extract()
        if number == 1:
            decide(world, only_offer(world), "wrong")
    with world.db.session() as session:
        assert [o.data_status for o in session.scalars(select(Offer))] == [REJECTED, REJECTED]
    assert len(world.llm.calls) == 1


def test_match_decision_can_be_undone(world):
    own(world)
    with world.db.session() as session:
        match = session.scalar(select(ProductMatch))
        decide_match(session, world.settings, match.id, False, NOW)
        assert match.rejected and match.decided_at
        decide_match(session, world.settings, match.id, None, NOW)
        assert (match.confirmed, match.rejected, match.decided_at) == (False, False, None)


# --- details, quality panel, upgrade ----------------------------------------------------------------------------------


def test_margin_only_with_a_purchase_price(world):
    without, with_cost = own(world), world.own_product("iPhone 14 128GB", 500, cost=400.0, currency="USD")
    with world.db.session() as session:
        assert product_detail(session, world.settings, NOW, without)["margin"] is None
        assert product_detail(session, world.settings, NOW, with_cost)["margin"] == {"amount": 100, "percent": 20}


def test_quality_panel(world):
    own(world, condition="")
    source = world.source()
    world.post(source, 1, offers=[usd(390), usd(380, condition="")])
    world.post(source, 2, when=NOW - timedelta(days=20), offers=[usd(390)])
    world.post(source, 3, offers=[usd(9, data_status=REVIEW), usd(8, data_status=REJECTED), usd(7, verified=False)])
    with world.db.session() as session:
        data = data_quality(session, world.settings, NOW)
    assert (data["prices"], data["confirmed"], data["review"], data["rejected"]) == (6, 3, 2, 1)
    assert (data["stale"], data["no_condition"], data["match_percent"]) == (1, 1, 100)
    assert data["incomplete"][0]["missing"] == ["condition"]


OLD_SCHEMA = """
CREATE TABLE competitors (id INTEGER NOT NULL PRIMARY KEY, name VARCHAR(200) NOT NULL UNIQUE, notes TEXT NOT NULL, is_own BOOLEAN NOT NULL, created_at DATETIME NOT NULL);
CREATE TABLE sources (id INTEGER NOT NULL PRIMARY KEY, competitor_id INTEGER NOT NULL REFERENCES competitors(id));
CREATE TABLE posts (id INTEGER NOT NULL PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id));
CREATE TABLE alerts (id INTEGER NOT NULL PRIMARY KEY);
CREATE TABLE offers (id INTEGER NOT NULL PRIMARY KEY, post_id INTEGER NOT NULL REFERENCES posts(id));
CREATE TABLE own_products (id INTEGER NOT NULL PRIMARY KEY, name VARCHAR(300) NOT NULL, product_key VARCHAR(300) NOT NULL UNIQUE, category VARCHAR(100) NOT NULL, price FLOAT, currency VARCHAR(3) NOT NULL, url VARCHAR(500) NOT NULL, updated_at DATETIME NOT NULL);
CREATE TABLE product_matches (id INTEGER NOT NULL PRIMARY KEY, own_product_id INTEGER NOT NULL REFERENCES own_products(id));
INSERT INTO own_products VALUES (7, 'iPhone', 'iphone', 'smartfon', 400, 'USD', '', '2026-12-01 00:00:00');
INSERT INTO product_matches VALUES (1, 7);
"""


def test_upgrade_keeps_the_data_and_makes_a_backup(tmp_path):
    path = tmp_path / "analyst.db"
    with sqlite3.connect(path) as raw:
        raw.executescript(OLD_SCHEMA)
    raw.close()
    db = Database(f"sqlite:///{path.as_posix()}")
    db.create_all()
    db.create_all()  # nothing to do the second time
    assert len(list((tmp_path / "backups").iterdir())) == 1
    with db.engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT id, name, price, condition, archived FROM own_products").all() == [
            (7, "iPhone", 400, "", 0)]
        assert connection.exec_driver_sql("SELECT own_product_id FROM product_matches").scalar() == 7
        connection.exec_driver_sql(
            "INSERT INTO own_products (name, product_key, category, currency, url, updated_at, condition) "
            "VALUES ('iPhone', 'iphone', '', 'USD', '', '2026-12-01', 'new')")  # new and used side by side
    db.dispose()


def test_a_new_database_has_the_schema_of_the_models(world):
    with world.db.engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_refresh_recalculates_stored_offers_once(world):
    source = world.source()
    world.post(source, 1, text=USED_POST.format(name=IPHONE, price=390), offers=[usd(390, storage="", condition="")])
    assert refresh(world.db, world.settings) == 1
    assert refresh(world.db, world.settings) == 0
    with world.db.session() as session:
        offer = session.scalar(select(Offer))
        assert (offer.storage, offer.condition, offer.color) == ("128gb", "used", "qora")
        assert product_key(IPHONE) == offer.product_key
        set_state(session, "attributes_version", None)


def test_conversion_between_two_foreign_currencies(world):
    rate(world, NOW.date(), 12_000)
    rate(world, NOW.date(), 120, "RUB")
    with world.db.session() as session:
        assert Rates(session).convert(10_000, "RUB", "USD", NOW.date()).amount == pytest.approx(100)
