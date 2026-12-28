"""Official exchange rates of the Central Bank of Uzbekistan. Only a date is sent, never our data."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, NamedTuple, Optional

import aiohttp
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .db import Database, ExchangeRate, Offer, OwnProduct, Post

log = logging.getLogger(__name__)
URL = "https://cbu.uz/uz/arkhiv-kursov-valyut/json/{currency}/{day}/"
BASE = "UZS"
LOOKBACK_DAYS = 90
MAX_FETCHES = 100
Fetch = Callable[[str, date], Awaitable[Any]]


class Conversion(NamedTuple):
    amount: float
    rate: Optional[float]  # so'm for one unit of the foreign currency; None = no conversion was needed
    rate_date: Optional[date]


class Rates:
    """All stored rates, for fast conversion."""

    def __init__(self, session: Session) -> None:
        self._rates = {(row.currency, row.day): (row.rate, row.rate_date) for row in session.scalars(select(ExchangeRate))}

    def convert(self, amount: float, source: str, target: str, day: date) -> Optional[Conversion]:
        """None when the rate of that day is unknown: an estimate would look like a fact."""
        if source == target:
            return Conversion(amount, None, None)
        value, shown = amount, None
        for currency, factor in ((source, 1), (target, -1)):
            if currency == BASE:
                continue
            found = self._rates.get((currency, day))
            if found is None:
                return None
            value *= found[0] ** factor
            shown = shown or found
        return Conversion(value, *shown) if shown else None


async def fetch_rate(currency: str, day: date) -> Any:
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as http:
        async with http.get(URL.format(currency=currency, day=day.isoformat())) as response:
            response.raise_for_status()
            return await response.json(content_type=None)


def parse_rate(data: Any, currency: str, day: date) -> tuple[float, date]:
    """Raises ``ValueError`` unless the reply is a plausible rate valid on ``day``."""
    try:
        row = data[0]
        rate = float(row["Rate"]) / float(row["Nominal"])
        rate_date = datetime.strptime(row["Date"], "%d.%m.%Y").date()
        code = row["Ccy"]
    except (LookupError, TypeError, ValueError, ZeroDivisionError):
        raise ValueError("unexpected reply") from None
    # On days off the bank returns the last published rate.
    if code != currency or not 0 < rate < 1e7 or not timedelta(0) <= day - rate_date <= timedelta(days=15):
        raise ValueError("implausible rate")
    return rate, rate_date


def _needed(session: Session, settings: Settings, now: datetime) -> list[tuple[str, date]]:
    offers = session.execute(select(Offer.currency, Offer.observed_at).where(
        Offer.price.is_not(None), Offer.currency.is_not(None),
        Offer.observed_at >= now - timedelta(days=LOOKBACK_DAYS))).all()
    currencies = {currency for currency, _ in offers} | set(session.scalars(select(OwnProduct.currency).distinct()))
    if len(currencies) < 2:
        return []  # nothing to convert
    queued = session.scalars(select(Post.published_at).where(
        Post.queued.is_(True), Post.published_at >= now - timedelta(days=LOOKBACK_DAYS))).all()
    days = {when.astimezone(settings.tz).date() for when in [when for _, when in offers] + list(queued)}
    known = {(currency, day) for currency, day in session.execute(select(ExchangeRate.currency, ExchangeRate.day))}
    return sorted(((c, d) for c in currencies - {BASE} for d in days if (c, d) not in known),
                  key=lambda item: item[1], reverse=True)[:MAX_FETCHES]


async def update_rates(db: Database, settings: Settings, now: datetime, fetch: Fetch = fetch_rate) -> int:
    """Store the missing rates. Problems are logged; affected prices simply stay uncompared."""
    with db.session() as session:
        needed = _needed(session, settings, now)
    added = 0
    for currency, day in needed:
        try:
            rate, rate_date = parse_rate(await fetch(currency, day), currency, day)
        except ValueError as exc:
            log.warning("Exchange rate %s %s: %s", currency, day, exc)
            continue
        except Exception as exc:  # network: try again at the next check
            log.warning("Exchange rates are not available: %s", type(exc).__name__)
            break
        with db.session() as session:
            session.merge(ExchangeRate(currency=currency, day=day, rate=rate, rate_date=rate_date, fetched_at=now))
        added += 1
    return added
