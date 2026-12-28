"""Accuracy rules: which prices may be used, and which may be compared with which.

Everything here is plain code. When something is unknown the answer is "not comparable"
with a reason, never an estimate.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median
from typing import Iterable, Optional

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, joinedload

from .attributes import (
    CONDITION, STORAGE, VERSION, color_of, condition_of, missing_attributes, names, required_attributes, storage_of,
)
from .config import Settings
from .db import (
    Competitor, Database, Offer, OwnProduct, Post, PriceReview, ProductMatch, get_state, set_state,
)
from .normalize import GENERAL_KEY
from .rates import Conversion, Rates

CONFIRMED, REVIEW, REJECTED = "confirmed", "review", "rejected"
MIN_CONFIDENCE = 0.5
USUAL_WINDOW = timedelta(days=90)
USUAL_SAMPLE = 3
HISTORY = timedelta(days=180)
TREND_MIN_DAYS = 14
_EPS = 1e-9


def percent_change(old: float, new: float) -> float:
    return (new - old) / old * 100


def usable_offers():
    """Offers that may be used as facts: verified by code or approved by a person, and not under review."""
    return and_(
        Offer.data_status == CONFIRMED,
        or_(Offer.approved.is_(True), and_(Offer.verified.is_(True), Offer.confidence >= MIN_CONFIDENCE)))


def matched_own(session: Session, competitor_key: str) -> list[OwnProduct]:
    """Our products confirmed as this one. A match covers our new and our used variant."""
    keys = select(OwnProduct.product_key).join(ProductMatch, ProductMatch.own_product_id == OwnProduct.id).where(
        ProductMatch.competitor_product_key == competitor_key, ProductMatch.confirmed.is_(True))
    return list(session.scalars(select(OwnProduct).where(
        OwnProduct.product_key.in_(keys), OwnProduct.archived.is_(False)).order_by(OwnProduct.id)))


# --- like with like -------------------------------------------------------------------


def differences(own: OwnProduct, offer: Offer) -> list[str]:
    """Why these two prices must not be compared ([] = same memory and condition)."""
    category = own.category or offer.category
    reasons = []
    missing = missing_attributes(category, own.product_key, own.storage, own.condition)
    if missing:
        reasons.append(f"bizning mahsulotda ko'rsatilmagan: {names(missing)}")
    required = required_attributes(category, own.product_key)
    for attribute, ours, theirs in ((STORAGE, own.storage, offer.storage), (CONDITION, own.condition, offer.condition)):
        label = names([attribute])
        if attribute in required and not theirs:
            reasons.append(f"e'londa {label} yozilmagan")
        elif ours and theirs and ours != theirs:
            reasons.append(f"{label} boshqa")
    return reasons


def local_day(when: datetime, settings: Settings) -> date:
    return when.astimezone(settings.tz).date()


def is_stale(offer: Offer, settings: Settings, now: datetime) -> bool:
    return now - offer.observed_at > timedelta(days=settings.stale_days)


def compare(own: OwnProduct, offer: Offer, rates: Rates, settings: Settings, now: datetime) -> tuple[Optional[Conversion], list[str]]:
    """Their price in our currency, or the reasons why it cannot be compared."""
    reasons = differences(own, offer)
    if offer.price_from:
        reasons.append("«dan boshlab» narxi")
    if is_stale(offer, settings, now):
        reasons.append("eskirgan")
    if offer.in_stock is False:
        reasons.append("sotilgan")
    converted = None
    if offer.price and offer.currency:
        converted = rates.convert(offer.price, offer.currency, own.currency, local_day(offer.observed_at, settings))
        if converted is None:
            reasons.append("shu kun kursi yo'q")
    return converted, reasons


# --- status of one extracted price ---------------------------------------------------------


def _usual_price(session: Session, offer: Offer, rates: Rates, settings: Settings) -> Optional[float]:
    """Median of the same product and condition in earlier posts, else our own confirmed price."""
    day = local_day(offer.observed_at, settings)
    rows = session.scalars(select(Offer).where(
        usable_offers(), Offer.product_key == offer.product_key, Offer.condition == offer.condition,
        Offer.price.is_not(None), Offer.price_from.is_(False), Offer.post_id != offer.post_id,
        Offer.content_hash != offer.content_hash,
        Offer.observed_at <= offer.observed_at, Offer.observed_at > offer.observed_at - USUAL_WINDOW)).all()
    by_post: dict[str, float] = {}
    for row in rows:
        converted = rates.convert(row.price, row.currency, offer.currency, local_day(row.observed_at, settings))
        if converted:
            by_post[row.content_hash] = min(converted.amount, by_post.get(row.content_hash, converted.amount))
    if len(by_post) >= USUAL_SAMPLE:
        return median(by_post.values())
    for own in matched_own(session, offer.product_key):
        if own.price and own.condition and own.condition == offer.condition:
            converted = rates.convert(own.price, own.currency, offer.currency, day)
            if converted:
                return converted.amount
    return None


def assess(session: Session, offer: Offer, settings: Settings, rates: Optional[Rates] = None) -> None:
    """Set ``data_status`` of a new offer. A person's earlier decision always wins."""
    if offer.data_status == REJECTED or offer.approved:
        return
    offer.data_status, offer.review_reason = CONFIRMED, ""
    if not offer.price:
        return
    if not offer.verified:
        offer.data_status = REVIEW
        offer.review_reason = ("valyutasi yozilmagan" if not offer.currency
                               else "narx yoki nom post matnida aniq topilmadi")
        return
    if offer.confidence < MIN_CONFIDENCE:
        offer.data_status, offer.review_reason = REVIEW, "narx shu mahsulotniki ekani aniq emas"
        return
    if offer.price_from or offer.product_key == GENERAL_KEY:
        return
    usual = _usual_price(session, offer, rates or Rates(session), settings)
    if usual:
        change = percent_change(usual, offer.price)
        if abs(change) + _EPS >= settings.suspicious_percent:
            offer.data_status = REVIEW
            offer.review_reason = f"odatdagi narxdan {abs(change):.0f}% {'past' if change < 0 else 'yuqori'}"


def carry_over_decision(session: Session, offer: Offer) -> None:
    """The same text posted or extracted again keeps what a person decided about it."""
    row = session.execute(
        select(PriceReview, Offer).join(Offer, Offer.id == PriceReview.offer_id).where(
            Offer.content_hash == offer.content_hash, Offer.product_key == offer.product_key,
            Offer.competitor_id == offer.competitor_id, Offer.id != offer.id,
            PriceReview.old_price == offer.price)
        .order_by(PriceReview.id.desc()).limit(1)).first()
    if row is None or row[0].decision == "undo":
        return
    offer.data_status, offer.approved = row[1].data_status, row[1].approved
    offer.price, offer.currency = row[1].price, row[1].currency


def set_attributes(offer: Offer, text: str, single: bool) -> None:
    offer.storage = storage_of(offer.name_raw)
    offer.condition = condition_of(text)
    offer.color = color_of(text) if single else ""  # which product has which colour is not clear


def refresh(db: Database, settings: Settings) -> int:
    """Recalculate attributes and statuses of all stored offers after the rules have changed."""
    with db.session() as session:
        if get_state(session, "attributes_version") == VERSION:
            return 0
        offers = session.scalars(select(Offer).options(joinedload(Offer.post)).order_by(Offer.observed_at, Offer.id)).all()
        in_post: dict[tuple[int, str], int] = defaultdict(int)
        for offer in offers:
            in_post[(offer.post_id, offer.content_hash)] += 1
        for offer in offers:
            # The text of an edited post is not the text the old offers were read from.
            text = offer.post.text if offer.content_hash == offer.post.content_hash else ""
            set_attributes(offer, text, in_post[(offer.post_id, offer.content_hash)] == 1)
        for own in session.scalars(select(OwnProduct).where(OwnProduct.storage == "")):
            own.storage = storage_of(own.name)
        session.flush()
        rates = Rates(session)
        for offer in offers:
            assess(session, offer, settings, rates)
            session.flush()
        set_state(session, "attributes_version", VERSION)
        return len(offers)


def review_price(session: Session, offer_id: int, decision: str, username: str, now: datetime, settings: Settings,
                 price: Optional[float] = None, currency: Optional[str] = None) -> Optional[Offer]:
    """correct / wrong / fix / undo. The original value stays in ``price_reviews``."""
    offer = session.get(Offer, offer_id)
    if offer is None or not offer.price:
        return None
    record = PriceReview(offer_id=offer.id, username=username, decision=decision, old_price=offer.price,
                         old_currency=offer.currency, created_at=now)
    if decision == "undo":
        first = session.scalar(select(PriceReview).where(PriceReview.offer_id == offer.id).order_by(PriceReview.id))
        if first is None:
            return None
        offer.price, offer.currency = first.old_price, first.old_currency
        offer.approved, offer.data_status = False, CONFIRMED
        assess(session, offer, settings)
        if offer.data_status == CONFIRMED:  # it was asked about once, so ask again
            offer.data_status, offer.review_reason = REVIEW, "qaror bekor qilindi"
    elif decision == "wrong":
        offer.approved, offer.data_status = False, REJECTED
    else:
        if decision == "fix":
            offer.price, offer.currency = price, currency
        if not offer.currency:
            raise ValueError("currency is required")
        offer.approved, offer.data_status = True, CONFIRMED
    record.new_price, record.new_currency = offer.price, offer.currency
    session.add(record)
    session.flush()
    return offer


# --- the current market --------------------------------------------------------------------------


@dataclass
class Listing:
    """One competitor price as seen from one of our products."""

    offer: Offer
    converted: Optional[Conversion]
    reasons: list[str]

    @property
    def used(self) -> bool:
        return not self.reasons and self.converted is not None

    @property
    def historic(self) -> bool:
        """Was a comparable price on its day, even if it is old or sold by now."""
        return self.converted is not None and not set(self.reasons) - {"eskirgan", "sotilgan"}


@dataclass
class MarketSummary:
    count: int = 0
    competitors: int = 0
    low: Optional[float] = None
    median: Optional[float] = None
    high: Optional[float] = None
    enough: bool = False
    percent: Optional[float] = None  # how far our price is from the median


@dataclass
class Trend:
    percent: float
    days: int
    count: int


@dataclass
class Market:
    """Everything needed to compare prices, loaded once per request or report."""

    session: Session
    settings: Settings
    now: datetime
    confirmed: bool = True  # False: proposed matches, which are never facts
    rates: Rates = field(init=False)

    def __post_init__(self) -> None:
        self.rates = Rates(self.session)
        self.keys: dict[str, set[str]] = defaultdict(set)
        for own_key, key in self.session.execute(
            select(OwnProduct.product_key, ProductMatch.competitor_product_key)
            .join(ProductMatch, ProductMatch.own_product_id == OwnProduct.id)
            .where(ProductMatch.confirmed.is_(self.confirmed), ProductMatch.rejected.is_(False))):
            self.keys[own_key].add(key)
        wanted = {key for keys in self.keys.values() for key in keys}
        self._offers: dict[str, list[Offer]] = defaultdict(list)
        for offer in self.session.scalars(
            select(Offer).join(Competitor, Competitor.id == Offer.competitor_id).where(
                Offer.product_key.in_(wanted), Offer.price.is_not(None), Offer.data_status != REJECTED,
                Offer.observed_at > self.now - HISTORY, Competitor.is_own.is_(False))
            .options(joinedload(Offer.competitor), joinedload(Offer.post))
            .order_by(Offer.observed_at.desc(), Offer.id.desc())):
            self._offers[offer.product_key].append(offer)

    def own_products(self) -> list[OwnProduct]:
        return list(self.session.scalars(
            select(OwnProduct).where(OwnProduct.archived.is_(False)).order_by(OwnProduct.name, OwnProduct.id)))

    def listings(self, own: OwnProduct) -> list[Listing]:
        """Newest first. Unusable ones stay in the list with the reason."""
        offers = [offer for key in self.keys.get(own.product_key, ()) for offer in self._offers[key]]
        offers.sort(key=lambda o: (o.observed_at, o.id), reverse=True)
        result: list[Listing] = []
        seen: set[tuple] = set()
        for offer in offers:
            converted, reasons = compare(own, offer, self.rates, self.settings, self.now)
            if offer.post.extracted and offer.content_hash != offer.post.content_hash:
                reasons.insert(0, "post keyin o'zgartirilgan")
            if offer.data_status == REVIEW or not (
                    offer.approved or (offer.verified and offer.confidence >= MIN_CONFIDENCE)):
                reasons.insert(0, "narx tekshirilmoqda")
            if not reasons:
                # New goods: a newer price replaces the old one. Used goods: every item is separate,
                # but the same item is often posted again.
                same = ((offer.competitor_id,) if offer.condition == "new"
                        else (offer.competitor_id, offer.price, offer.currency, offer.color))
                if same in seen:
                    reasons.append("takroriy e'lon yoki yangiroq narxi bor")
                seen.add(same)
            result.append(Listing(offer, converted, reasons))
        return result

    def summary(self, own: OwnProduct, listings: Optional[list[Listing]] = None) -> MarketSummary:
        used = [item for item in (self.listings(own) if listings is None else listings) if item.used]
        if not used:
            return MarketSummary()
        amounts = [item.converted.amount for item in used]
        competitors = len({item.offer.competitor_id for item in used})
        result = MarketSummary(len(used), competitors, min(amounts), None, max(amounts))
        if len(used) >= self.settings.min_market_prices and competitors >= self.settings.min_market_competitors:
            result.enough, result.median = True, median(amounts)
            if own.price:
                result.percent = percent_change(result.median, own.price)
        return result

    def trend(self, own: OwnProduct, listings: list[Listing]) -> Optional[Trend]:
        """Median of the later half of the period against the earlier half."""
        points = [(item.offer.observed_at, item.converted.amount) for item in listings
                  if item.historic]
        if len(points) < 4:
            return None
        first, last = min(p[0] for p in points), max(p[0] for p in points)
        if last - first < timedelta(days=TREND_MIN_DAYS):
            return None
        middle = first + (last - first) / 2
        early = [amount for when, amount in points if when <= middle]
        late = [amount for when, amount in points if when > middle]
        if len(early) < 2 or len(late) < 2:
            return None
        return Trend(percent_change(median(early), median(late)), (last - first).days, len(points))

    def by_competitor(self, own: OwnProduct) -> list[tuple[Offer, Conversion]]:
        """The newest comparable price of every competitor."""
        result: dict[int, tuple[Offer, Conversion]] = {}
        for item in self.listings(own):
            if item.used:
                result.setdefault(item.offer.competitor_id, (item.offer, item.converted))
        return [result[key] for key in sorted(result)]
