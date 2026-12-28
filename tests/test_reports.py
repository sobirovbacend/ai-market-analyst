from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from analyst.db import OwnPrice, Report
from analyst.llm import LLMBudgetExceeded, LLMError, LLMLimitError
from analyst.reports import AI_TITLE, FACTS_TITLE, build_facts, period_for
from analyst.scheduler import build_scheduler, catch_up, last_poll_time, missed_reports, poll_missed

from .conftest import NOW

A55 = "Samsung Galaxy A55"
YESTERDAY = NOW - timedelta(days=1)


def seed(world) -> int:
    source = world.source()
    world.post(source, 1, when=NOW - timedelta(days=4), views=100, offers=[{"name": A55, "price": 1_450_000, "condition": "new"}])
    world.post(source, 2, when=YESTERDAY, views=900, media="video", text="A55 <arzon>",
               offers=[{"name": A55, "price": 1_290_000, "condition": "new", "is_promo": True, "promo_text": "Bahorgi chegirma"}])
    world.post(source, 3, when=YESTERDAY, views=50, offers=[{"name": "Redmi 13", "price": 990_000}, {"name": "Soxta 77", "price": 7_777, "verified": False}])
    world.post(source, 4, when=NOW - timedelta(days=2), views=60, offers=[{"name": "Redmi 13C", "price": 800_000}])
    return source


def split(text: str) -> tuple[str, str]:
    assert text.index(FACTS_TITLE) < text.index(AI_TITLE)
    facts, ai = text.split(AI_TITLE)
    return facts, ai


async def test_daily_report_separates_facts_and_ai(world):
    seed(world)
    world.llm.replies = [lambda user: {
        "insights": [{"text": "Raqobatchi narxni 1 290 000 so'mga tushirdi", "confidence": "yuqori", "facts": ["F2"]},
                     {"text": "Manbasiz gap", "confidence": "yuqori", "facts": ["F99"]}],
        "recommendations": [{"text": "A55 narxini ko'rib chiqing", "confidence": "aniq", "facts": ["F2"]}]}]
    report = await world.service.report("daily")
    facts, ai = split(report.text)
    assert "1 450 000 so'm → 1 290 000 so'm (−11%)" in facts and "Redmi 13" in facts and "Bahorgi chegirma" in facts
    assert "Soxta" not in report.text
    assert "2 ta post" in facts and "&lt;arzon&gt;" in facts
    lines = facts.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("• [F"):
            assert lines[index + 1].strip().startswith("https://t.me/")  # every fact has a source
    assert "narxni 1 290 000" in ai and "Ishonchlilik: yuqori. Asos: F2" in ai
    assert "Manbasiz" not in ai  # no real source
    assert "Ishonchlilik: past" in ai  # an unknown confidence level becomes the lowest
    sent = json.loads(world.llm.calls[0].user)
    assert world.llm.calls[0].model == "sonnet" and set(sent["facts"][0]) == {"id", "section", "text"}


@pytest.mark.parametrize("text", ["Narx 999 000 bo'ladi", "7 kun ichida narxni tushiring"])
async def test_a_number_missing_from_the_facts_is_never_shown(world, text):
    seed(world)
    bad = {"insights": [], "recommendations": [{"text": text, "confidence": "yuqori", "facts": ["F2"]}]}
    good = {"insights": [], "recommendations": [{"text": "Narxni ko'rib chiqing", "confidence": "past", "facts": ["F2"]}]}
    world.llm.replies = [bad, good]
    assert "Narxni ko'rib chiqing" in split((await world.service.report("daily")).text)[1]
    world.llm.replies = [bad, bad]
    facts, ai = split((await world.service.report("daily")).text)
    assert text not in ai and "hozircha yo'q" in ai and "1 290 000" in facts


@pytest.mark.parametrize("error, reason", [
    (LLMLimitError("x"), "limiti tugagan"), (LLMBudgetExceeded("x"), "chegarasiga"), (LLMError("x"), "javob bermadi"),
    (RuntimeError("x"), "javob bermadi")])
async def test_facts_are_reported_without_claude(world, error, reason):
    seed(world)
    world.llm.replies = [error]
    facts, ai = split((await world.service.report("daily")).text)
    assert "1 290 000" in facts and reason in ai


async def test_unconfirmed_match_is_not_a_fact(world):
    seed(world)
    world.own_product("Bizning A55", 1_390_000, matched=A55, condition="new", confirmed=False)
    world.own_product("Bizning Redmi", 900_000, matched="Redmi 13", confirmed=True)
    facts, rest = split((await world.service.report("weekly")).text)
    assert "Bizning Redmi" in facts and "Bizning A55" not in facts
    assert "🤖 taxminiy moslik: Bizning A55" in rest
    assert "Bizning A55" not in world.llm.calls[0].user


async def test_weekly_sections_and_charts(world):
    source = seed(world)
    world.source("Biz do'kon", "ours", own=True, cid=2)
    product = world.own_product("Bizning A55", 1_390_000, matched=A55, condition="new")
    with world.db.session() as session:
        session.add(OwnPrice(own_product_id=product, price=1_390_000, currency="UZS", since=NOW - timedelta(days=20)))
    for i in range(2):
        world.post(source, 20 + i, when=YESTERDAY, offers=[{"name": "Honor X9", "price": 3_000_000}])
    report = await world.service.report("weekly")
    facts, _ = split(report.text)
    for part in ("Nima yaxshi ketyapti", "«aksiya»", "«video»", "Bizning narxlar", "Bizda yo'q mahsulotlar", "Honor X9: 2 ta postda",
                 "Biz do'kon (biz)", "oldingi davrda"):
        assert part in facts
    charts = world.service.charts(report)
    assert len(charts) == 3 and all(image.startswith(b"\x89PNG") for _, image in charts)


async def test_monthly_trends(world):
    seed(world)
    facts, _ = split((await world.service.report("monthly")).text)
    assert "Narxi tushgan holatlar: 1 ta" in facts


async def test_empty_database_does_not_call_claude(world):
    text = (await world.service.report("daily")).text
    assert "ma'lumot yo'q" in text and world.llm.calls == []


def test_periods(world):
    start, end = period_for("daily", NOW, world.settings)
    assert start == datetime(2026, 3, 8, 19, tzinfo=timezone.utc) and end - start == timedelta(days=1)
    start, end = period_for("monthly", datetime(2026, 3, 1, 5, tzinfo=timezone.utc), world.settings)
    assert (start.month, start.day, end.month, end.day) == (2, 1, 3, 1)


async def test_scheduled_report_is_made_and_sent_once(world):
    seed(world)
    assert missed_reports(world.service) == ["daily"]
    ticks = []

    async def deliver():
        ticks.extend(await world.deliver())

    async def propose():
        return None

    with world.db.session() as session:
        from analyst.db import set_state

        set_state(session, "last_poll_at", NOW.isoformat())
    await catch_up(world.service, deliver, propose)
    world.restart()
    await catch_up(world.service, deliver, propose)
    assert sum("Kunlik hisobot" in text for text in ticks) == 1
    with world.db.session() as session:
        assert len(session.scalars(select(Report)).all()) == 1


def test_missed_poll_detection(world):
    # 14:00 local: the 14:00 poll is due.
    assert last_poll_time(world.settings, NOW) == NOW
    assert not poll_missed(world.service)  # no channels yet
    world.source()
    assert poll_missed(world.service)
    from analyst.db import set_state

    with world.db.session() as session:
        set_state(session, "last_poll_at", NOW.isoformat())
    assert not poll_missed(world.service)
    world.clock.advance(hours=7)
    assert poll_missed(world.service)


def test_scheduler_jobs(world):
    async def nothing():
        return None

    jobs = {job.id for job in build_scheduler(world.service, nothing, nothing).get_jobs()}
    assert jobs == {"poll-0830", "poll-1400", "poll-2000", "report-daily", "deliver"}  # all reports share 09:00


def test_facts_ignore_inactive_channels(world):
    source = seed(world)
    from analyst.db import Source

    with world.db.session() as session:
        session.get(Source, source).active = False
        session.flush()
        assert build_facts(session, "daily", *period_for("daily", NOW, world.settings), world.settings, NOW).items == []
