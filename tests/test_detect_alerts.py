from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from analyst.alerts import create_alert, set_alerts_enabled, split_message
from analyst.db import Alert, Offer, Post, Source
from analyst.detect import detect_channel_activity, detect_offers, retract_wrong_alerts
from analyst.matching import decide_match, pending_matches
from analyst.web.overview import overview

from .conftest import NOW

A55 = "Samsung Galaxy A55 128GB"


def alerts(world, kind: str | None = None) -> list[Alert]:
    with world.db.session() as session:
        rows = session.scalars(select(Alert).order_by(Alert.id)).all()
    return [row for row in rows if kind is None or row.kind == kind]


def detect(world, *post_ids: int) -> None:
    with world.db.session() as session:
        detect_offers(session, world.settings, post_ids, world.clock())


def price_step(world, old: float, new: float, **new_offer) -> None:
    source = world.source()
    goods = {"name": A55, "condition": "new"}
    world.post(source, 1, when=NOW - timedelta(days=2), offers=[goods | {"price": old}], backfill=True)
    detect(world, world.post(source, 2, offers=[goods | {"price": new} | new_offer]))


@pytest.mark.parametrize("new, expected", [(951_000, 0), (950_000, 1), (1_049_000, 0), (1_050_000, 1)])
def test_price_change_threshold(world, new, expected):
    price_step(world, 1_000_000, new)
    assert len(alerts(world, "price_change")) == expected


def test_price_alert_text(world):
    world.own_product(A55, 1_390_000, matched=A55, condition="new")
    price_step(world, 1_450_000, 1_290_000)
    text = alerts(world, "price_change")[0].text
    for part in ("📉 Narx tushdi — Raqobatchi X", f"Mahsulot: {A55}", "1 450 000 so'm → 1 290 000 so'm (−11%)",
                 "Bizda: 1 390 000 so'm (biz 7.8% qimmatmiz)", "Manba: https://t.me/shop_x/2"):
        assert part in text
    assert alerts(world, "price_change")[0].severity == "important"


@pytest.mark.parametrize("change", [{"currency": "USD"}, {"price_from": True}, {"verified": False}, {"confidence": 0.3}])
def test_incomparable_or_unverified_prices_do_not_alert(world, change):
    price_step(world, 1_000_000, 500_000, **change)
    assert alerts(world, "price_change") == []


@pytest.mark.parametrize("price, confirmed, expected", [(951_000, True, 0), (950_000, True, 1), (900_000, False, 0)])
def test_cheaper_than_us(world, price, confirmed, expected):
    world.own_product("Galaxy A55", 1_000_000, matched=A55, confirmed=confirmed)
    detect(world, world.post(world.source(), 1, offers=[{"name": A55, "price": price}]))
    assert len(alerts(world, "cheaper")) == expected


def test_confirming_a_match_checks_the_current_price(world):
    world.own_product("Galaxy A55", 1_000_000, matched=A55, confirmed=False)
    world.post(world.source(), 1, offers=[{"name": A55, "price": 800_000}])
    with world.db.session() as session:
        decide_match(session, world.settings, pending_matches(session)[0].id, True, NOW)
    assert len(alerts(world, "cheaper")) == 1


def test_new_product_only_once(world):
    source = world.source()
    first = world.post(source, 1, offers=[{"name": A55, "price": 1}])
    detect(world, first)
    detect(world, first)
    detect(world, world.post(source, 2, when=NOW + timedelta(hours=1), offers=[{"name": A55, "price": 1}]))
    assert len(alerts(world, "new_product")) == 1


@pytest.mark.parametrize("days, expected", [(6.9, 0), (7.1, 1)])
def test_promo_once_in_seven_days(world, days, expected):
    source = world.source()
    promo = {"name": A55, "price": 1, "is_promo": True, "promo_text": "1+1"}
    world.post(source, 1, when=NOW - timedelta(days=days), offers=[promo], backfill=True)
    detect(world, world.post(source, 2, offers=[promo]))
    assert len(alerts(world, "promo")) == expected


@pytest.mark.parametrize("today, expected", [(3, 0), (4, 1)])
def test_activity_twice_the_average(world, today, expected):
    source = world.source()
    number = 0
    for day in range(1, 15):
        for hour in (1, 5):  # two posts on each of the 14 previous days
            number += 1
            world.post(source, number, when=NOW - timedelta(days=day, hours=hour))
    for i in range(today):
        world.post(source, 100 + i, when=NOW - timedelta(hours=i + 1))
    with world.db.session() as session:
        detect_channel_activity(session, world.settings, session.get(Source, source), NOW)
        detect_channel_activity(session, world.settings, session.get(Source, source), NOW)
    assert len(alerts(world, "activity")) == expected


@pytest.mark.parametrize("views, expected", [(199, 0), (200, 1)])
def test_hot_post(world, views, expected):
    source = world.source()
    for i in range(6):
        world.post(source, i + 1, when=NOW - timedelta(days=5 + i), views=100)
    world.post(source, 50, when=NOW - timedelta(hours=5), views=views)
    with world.db.session() as session:
        detect_channel_activity(session, world.settings, session.get(Source, source), NOW)
    assert len(alerts(world, "hot_post")) == expected


def test_our_own_channel_never_alerts(world):
    detect(world, world.post(world.source(own=True), 1, offers=[{"name": A55, "price": 1, "is_promo": True}]))
    assert alerts(world) == []


def add_alert(world, key: str, severity: str) -> None:
    with world.db.session() as session:
        create_alert(session, kind="x", severity=severity, text=f"matn {key}", dedupe_key=key, now=world.clock())


async def test_quiet_hours_digest_and_no_duplicates(world):
    world.clock.now = datetime(2026, 3, 10, 19, 0, tzinfo=timezone.utc)  # 00:00 in Tashkent
    for key in ("i1", "i2", "i1"):
        add_alert(world, key, "info")
    add_alert(world, "important", "important")
    assert await world.deliver() == ["matn important"]
    world.restart()
    assert await world.deliver() == []
    world.clock.advance(hours=8)
    morning = await world.deliver()
    assert len(morning) == 1 and "matn i1" in morning[0] and "matn i2" in morning[0]
    assert await world.deliver() == []


async def test_failed_send_is_retried(world):
    add_alert(world, "a", "important")

    async def broken(*_args):
        raise OSError("offline")

    await world.service.deliver(broken, broken)
    assert await world.deliver() == ["matn a"]


async def test_switched_off_alerts_are_not_sent_later(world):
    with world.db.session() as session:
        set_alerts_enabled(session, False)
    add_alert(world, "a", "important")
    world.health.error("collector", "boom")
    assert len(await world.deliver()) == 1  # only the system problem
    with world.db.session() as session:
        set_alerts_enabled(session, True)
    assert await world.deliver() == []


def test_split_message_keeps_lines_and_limit():
    text = "\n".join(f"<b>{i}</b> " + "😀" * 50 for i in range(200))
    parts = split_message(text)
    assert "\n".join(parts) == text
    assert all(len(p.encode("utf-16-le")) // 2 <= 4096 and p.count("<b>") == p.count("</b>") for p in parts)
    assert all(len(p) <= 4096 for p in split_message("<b>" + "&amp;" * 5000 + "</b>"))


@pytest.mark.parametrize("condition", ["used", ""])
def test_another_used_item_is_not_a_price_change(world, condition):
    price_step(world, 1_100, 755, condition=condition)
    assert alerts(world, "price_change") == []


def test_edited_price_of_a_used_item_is_a_price_change(world):
    post = world.post(world.source(), 1, when=NOW - timedelta(days=2), offers=[{"name": A55, "price": 1_100}])
    with world.db.session() as session:
        first = session.scalar(select(Offer))
        session.get(Post, post).content_hash = "edited"
        session.add(Offer(post_id=post, competitor_id=first.competitor_id, content_hash="edited", observed_at=NOW,
                          name_raw=A55, product_key=first.product_key, price=900, currency="UZS", confidence=0.9,
                          verified=True, storage="128gb", condition="used"))
    detect(world, post)
    assert len(alerts(world, "price_change")) == 1


async def test_wrong_old_alerts_are_withdrawn_once(world):
    source = world.source()
    own = world.own_product(A55, 1_000, condition="")
    old = world.post(source, 1, when=NOW - timedelta(days=2), offers=[{"name": A55, "price": 1_100}])
    new = world.post(source, 2, offers=[{"name": A55, "price": 755}])
    with world.db.session() as session:
        offer = session.scalar(select(Offer.id).where(Offer.post_id == new))
        for kind, payload in (("price_change", {"old": 1_100}), ("cheaper", {"own_product_id": own}), ("promo", {})):
            create_alert(session, kind=kind, severity="important", text=kind, dedupe_key=kind, now=NOW,
                         payload={"offer_id": offer} | payload)
        assert old and retract_wrong_alerts(session) == 2 and retract_wrong_alerts(session) == 0
    assert await world.deliver() == ["promo"]
    assert overview(world.db, world.settings, NOW)["today"]["price_change"] == 0
