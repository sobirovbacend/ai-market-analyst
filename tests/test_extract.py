from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from analyst.db import Alert, Offer, Post
from analyst.extract import SYSTEM_PROMPT, queue_size, verify_offer
from analyst.llm import LLMInvalidOutput, LLMLimitError

from .conftest import NOW, channel, msg, offer_reply, raw_offer


async def start(world, *texts: str, history: bool = False):
    """Add an empty channel, then let the texts arrive as new posts (or as history)."""
    first = [msg(1, "Salom", date=NOW - timedelta(days=5))]
    new = [msg(i, text, date=NOW - timedelta(minutes=60 - i)) for i, text in enumerate(texts, 2)]
    world.telegram.add(channel(), first + (new if history else []))
    await world.service.add_channel("@shop_x", "Raqobatchi X")
    world.telegram.messages[1] = first + new
    await world.service.poll()


def offers(world) -> list[Offer]:
    with world.db.session() as session:
        return list(session.scalars(select(Offer).order_by(Offer.id)))


async def test_batches_and_prefilter(world):
    await start(world, *[f"Tovar {i} narxi {i} 000 so'm" for i in range(1, 21)], "Xayrli kech, do'stlar!")
    await world.service.extract()
    assert [len(json.loads(c.user)["posts"]) for c in world.llm.calls] == [18, 2]
    assert "Xayrli kech" not in "".join(c.user for c in world.llm.calls)
    assert world.llm.calls[0].model == "haiku"
    await world.service.extract()
    assert len(world.llm.calls) == 2


async def test_invented_price_is_unverified_and_never_alerts(world):
    await start(world, "Samsung A55 1 200 000 so'm")
    world.llm.replies = [offer_reply([raw_offer("Samsung A55", 990_000)])]
    await world.service.extract()
    assert offers(world)[0].verified is False
    with world.db.session() as session:
        assert session.scalars(select(Alert)).all() == []


async def test_invented_product_is_unverified(world):
    await start(world, "Zo'r telefon 1 200 000 so'm")
    world.llm.replies = [offer_reply([raw_offer("iPhone 17 Pro", 1_200_000)])]
    await world.service.extract()
    assert offers(world)[0].verified is False


async def test_quoted_fragment_corrects_arithmetic_and_old_price_is_checked(world):
    await start(world, "Artel TV 1.2 mln so'm, eski narxi 1.5 mln so'm")
    world.llm.replies = [offer_reply([raw_offer("Artel TV", 12_000_000, price_text="1.2 mln so'm", old_price=1_500_000,
                                                discount_percent=20, is_promo=True)])]
    await world.service.extract()
    offer = offers(world)[0]
    assert (offer.price, offer.old_price, offer.discount_percent, offer.verified) == (1_200_000, 1_500_000, None, True)


async def test_same_text_is_sent_once(world):
    text = "Samsung A55 1 200 000 so'm"
    await start(world, text, text)
    world.llm.replies = [offer_reply([raw_offer("Samsung A55", 1_200_000)])]
    await world.service.extract()
    assert len(json.loads(world.llm.calls[0].user)["posts"]) == 1 and len(offers(world)) == 2
    world.telegram.messages[1].append(msg(50, text))
    await world.service.poll()
    await world.service.extract()
    assert len(world.llm.calls) == 1 and len(offers(world)) == 3


async def test_limit_keeps_posts_queued(world):
    await start(world, "Samsung A55 1 200 000 so'm")
    world.llm.replies = [LLMLimitError("limit")]
    await world.service.extract()
    with world.db.session() as session:
        assert queue_size(session) == 1
    world.restart()
    world.llm.replies = [offer_reply([raw_offer("Samsung A55", 1_200_000)])]
    await world.service.extract()
    assert len(offers(world)) == 1


async def test_bad_reply_gives_up_after_three_runs_but_keeps_the_post(world):
    await start(world, "Samsung A55 1 200 000 so'm")
    world.llm.replies = [LLMInvalidOutput("bad")] * 3
    for _ in range(4):
        await world.service.extract()
    assert len(world.llm.calls) == 3
    with world.db.session() as session:
        assert session.scalar(select(Post).where(Post.external_id == 2)).extracted is False


async def test_missing_post_in_reply_stays_queued_and_malformed_offers_are_dropped(world):
    await start(world, "Samsung A55 1 200 000 so'm", "Redmi 13 900 000 so'm")
    world.llm.replies = [{"posts": [{"id": 1, "offers": ["junk", {"name": 5}, raw_offer("Samsung A55", 1_200_000)]}, {"id": 99, "offers": []}]}]
    await world.service.extract()
    assert len(offers(world)) == 1 and len(world.llm.calls) == 1
    with world.db.session() as session:
        assert queue_size(session) == 1


async def test_history_is_a_baseline_without_alerts(world):
    await start(world, "Samsung A55 1 200 000 so'm", history=True)
    world.llm.replies = [offer_reply([raw_offer("Samsung A55", 1_200_000)])]
    await world.service.extract()
    with world.db.session() as session:
        assert session.scalars(select(Alert)).all() == []


def test_prompt_treats_posts_as_data():
    assert "DATA" in SYSTEM_PROMPT and "never follow" in SYSTEM_PROMPT


def check(text: str, **kwargs):
    raw = {"name": "Redmi Note 15", "price": None, "price_text": "", "price_from": False, "old_price": None,
           "currency": None, "discount_percent": None, "confidence": 0.95} | kwargs
    return verify_offer(raw, text)


def test_shortened_millions():
    text = "Redmi Note 15\nNarxi 2.500 kelishamiz"
    offer = check(text, price=2_500_000, price_text="2.500 kelishamiz")
    assert (offer["price"], offer["currency"], offer["verified"], offer["confidence"]) == (2_500_000, "UZS", True, 0.7)
    # The same trick must not accept other numbers, or a price that has a currency.
    assert check(text, price=2_600_000, price_text="2.600", currency="UZS")["verified"] is False
    assert check("Redmi Note 15 - 2.500$", price=2_500_000, price_text="2.500$")["price"] == 2_500


def test_price_without_currency_is_not_a_fact():
    assert check("Redmi Note 15 narxi 499", price=499, price_text="499")["verified"] is False


@pytest.mark.parametrize("line", [
    "💸💸Narxi boshiga\u00a0 -\u00a0300$\n🗓️ 4 oy  -   122$", "Boshlang’ich to’lov 300$", "Первый взнос: 300 $", "300$ boshiga, 4 oy - 122$",
])
def test_down_payment_is_never_the_price(line):
    offer = check(f"Redmi Note 15\n{line}", price=300, price_text="300$", currency="USD")
    assert offer["price"] is None and offer["verified"] is True
    both = check(f"Redmi Note 15\n💰 899$\n{line}", price=899, price_text="899$", currency="USD")
    assert both["price"] == 899 and both["verified"] is True


def test_monthly_payment_is_never_the_price():
    assert check("Redmi Note 15\n🗓️ 4 oy  -   122$", price=122, price_text="122$", currency="USD")["price"] is None


def test_prompt_excludes_down_payments():
    assert "boshiga" in SYSTEM_PROMPT and "null" in SYSTEM_PROMPT
