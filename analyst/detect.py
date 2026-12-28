"""Deterministic change detection. No AI here, so every alert can be checked."""

from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable, Optional

from sqlalchemy import func, or_, and_, select, true
from sqlalchemy.orm import Session, joinedload

from .alerts import create_alert
from .config import Settings
from .db import Alert, Competitor, Offer, OwnProduct, Post, ProductMatch, Source, get_state, set_state
from .normalize import GENERAL_KEY, format_money
from .quality import _EPS, compare, differences, matched_own, percent_change, usable_offers
from .rates import Rates

CHEAPER_PERCENT = 5.0
PROMO_WINDOW = timedelta(days=7)
ACTIVITY_BASE_DAYS = 14
MIN_ACTIVITY_POSTS = 3
HOT_BASE = timedelta(days=30)
HOT_RECENT = timedelta(days=3)
MIN_HOT_SAMPLE = 5
FACTOR = 2.0
ALERT_RULES = "2"


def esc(text: str) -> str:
    return html.escape(text, quote=False)


def format_percent(value: float) -> str:
    text = f"{abs(value):.1f}".rstrip("0").rstrip(".")
    return f"{'+' if value > 0 else '−'}{text}%"


def representative(offers: Iterable[Offer]) -> Optional[Offer]:
    """One price per post and product: the lowest one (posts may list several variants)."""
    priced = [offer for offer in offers if offer.price]
    return min(priced, key=lambda o: (o.price, o.id)) if priced else None


def previous_offer(session: Session, offer: Offer) -> Optional[Offer]:
    """The last verified price of the same goods before this observation.

    New goods of one shop are interchangeable. Every used item is its own goods: another post is
    another item (other battery, colour, seller), so only an edit of the same post is a price change.
    """
    base = select(Offer).where(
        true() if offer.condition == "new" else Offer.post_id == offer.post_id,
        usable_offers(), Offer.competitor_id == offer.competitor_id, Offer.product_key == offer.product_key,
        Offer.price.is_not(None), Offer.condition == offer.condition,
        or_(Offer.post_id != offer.post_id, Offer.content_hash != offer.content_hash),
        or_(Offer.observed_at < offer.observed_at,
            and_(Offer.observed_at == offer.observed_at, Offer.id < offer.id)),
    )
    last = session.scalar(base.order_by(Offer.observed_at.desc(), Offer.id.desc()).limit(1))
    if last is None:
        return None
    return representative(session.scalars(base.where(
        Offer.post_id == last.post_id, Offer.content_hash == last.content_hash,
        Offer.observed_at == last.observed_at,
    )))


def comparable(a: Offer, b: Offer) -> bool:
    return a.currency == b.currency and a.price_from == b.price_from and a.condition == b.condition


def own_line(own: OwnProduct, offer: Offer, theirs: float) -> str:
    """``theirs`` is their price in our currency."""
    line = f"Bizda: {format_money(own.price, own.currency)}"
    diff = percent_change(theirs, own.price)
    if abs(diff) < 0.05:
        return line + " (narx bir xil)"
    word = "qimmatmiz" if diff > 0 else "arzonmiz"
    return line + f" (biz {format_percent(diff)[1:]} {word})"


def _price_label(offer: Offer) -> str:
    return format_money(offer.price, offer.currency) + (" dan boshlab" if offer.price_from else "")


def _detect_price_change(session: Session, settings: Settings, offer: Offer, now: datetime) -> None:
    old = previous_offer(session, offer)
    if old is None or not comparable(old, offer):
        return
    change = percent_change(old.price, offer.price)
    if abs(change) + _EPS < settings.price_change_percent:
        return
    head = "📉 Narx tushdi" if change < 0 else "📈 Narx oshdi"
    lines = [
        f"<b>{head} — {esc(offer.competitor.name)}</b>",
        f"Mahsulot: {esc(offer.name_raw)}",
        f"{format_money(old.price, old.currency)} → {_price_label(offer)} ({format_percent(change)})",
    ]
    for own in matched_own(session, offer.product_key):
        theirs, reasons = compare(own, offer, Rates(session), settings, now)
        if own.price and theirs and not reasons:
            lines.append(own_line(own, offer, theirs.amount))
            break
    lines.append(f"Manba: {offer.post.url}")
    create_alert(
        session, kind="price_change", severity="important", text="\n".join(lines), now=now,
        dedupe_key=f"price:{offer.competitor_id}:{offer.product_key}:{offer.post_id}:{old.price}:{offer.price}",
        payload={"offer_id": offer.id, "old": old.price, "new": offer.price, "percent": round(change, 4)},
    )


def retract_wrong_alerts(session: Session) -> int:
    """Withdraw stored price alerts that compared different goods (the rule before retracting existed)."""
    if get_state(session, "alert_rules") == ALERT_RULES:
        return 0
    count = 0
    for alert in session.scalars(select(Alert).where(
            Alert.kind.in_(("price_change", "cheaper")), Alert.retracted.is_(False))):
        payload = alert.payload or {}
        offer = session.get(Offer, payload.get("offer_id") or 0)
        if alert.kind == "price_change":
            old = previous_offer(session, offer) if offer else None
            wrong = old is None or old.price != payload.get("old")
        else:
            own = session.get(OwnProduct, payload.get("own_product_id") or 0)
            wrong = offer is None or own is None or bool(differences(own, offer))
        if wrong:
            alert.retracted = True
            count += 1
    set_state(session, "alert_rules", ALERT_RULES)
    return count


def _detect_cheaper(session: Session, settings: Settings, offer: Offer, now: datetime) -> None:
    """Only a confirmed match with the same memory and condition can be "cheaper than ours"."""
    for own in matched_own(session, offer.product_key):
        theirs, reasons = compare(own, offer, Rates(session), settings, now)
        if not own.price or theirs is None or reasons:
            continue
        diff = percent_change(own.price, theirs.amount)
        if diff - _EPS > -CHEAPER_PERCENT:
            continue
        text = "\n".join([
            f"<b>⚠️ Raqobatchi bizdan arzon — {esc(offer.competitor.name)}</b>",
            f"Mahsulot: {esc(offer.name_raw)}",
            f"Raqobatchida: {_price_label(offer)} ({format_percent(diff)})",
            own_line(own, offer, theirs.amount),
            *([f"Kurs: 1 birlik = {format_money(theirs.rate, 'UZS')} ({theirs.rate_date:%d.%m.%Y})"] if theirs.rate else []),
            f"Manba: {offer.post.url}",
        ])
        create_alert(
            session, kind="cheaper", severity="important", text=text, now=now,
            dedupe_key=f"cheaper:{own.id}:{offer.competitor_id}:{offer.product_key}:{offer.price}:{own.price}",
            payload={"offer_id": offer.id, "own_product_id": own.id, "percent": round(diff, 4)},
        )


def _earlier(offer: Offer):
    return and_(
        usable_offers(), Offer.competitor_id == offer.competitor_id, Offer.product_key == offer.product_key,
        Offer.post_id != offer.post_id,
    )


def _detect_new_product(session: Session, offer: Offer, now: datetime) -> None:
    if offer.product_key == GENERAL_KEY or session.scalar(select(Offer.id).where(_earlier(offer)).limit(1)):
        return
    price = f"\nNarxi: {_price_label(offer)}" if offer.price else ""
    create_alert(
        session, kind="new_product", severity="info", now=now,
        text=f"<b>🆕 Yangi mahsulot — {esc(offer.competitor.name)}</b>\n{esc(offer.name_raw)}{price}\n"
             f"Manba: {offer.post.url}",
        dedupe_key=f"new:{offer.competitor_id}:{offer.product_key}", payload={"offer_id": offer.id},
    )


def _detect_promo(session: Session, offer: Offer, now: datetime) -> None:
    if session.scalar(select(Offer.id).where(
        _earlier(offer), Offer.is_promo.is_(True),
        Offer.observed_at > offer.observed_at - PROMO_WINDOW, Offer.observed_at <= offer.observed_at,
    ).limit(1)):
        return
    lines = [f"<b>🎁 Yangi aksiya — {esc(offer.competitor.name)}</b>", esc(offer.name_raw)]
    if offer.promo_text:
        lines.append(esc(offer.promo_text[:300]))
    if offer.price and offer.old_price:
        lines.append(f"{format_money(offer.old_price, offer.currency)} → {_price_label(offer)}")
    elif offer.price:
        lines.append(f"Narxi: {_price_label(offer)}")
    if offer.discount_percent:
        lines.append(f"Chegirma: {offer.discount_percent:g}%")
    lines.append(f"Manba: {offer.post.url}")
    create_alert(
        session, kind="promo", severity="info", text="\n".join(lines), now=now,
        dedupe_key=f"promo:{offer.competitor_id}:{offer.product_key}:{offer.post_id}",
        payload={"offer_id": offer.id},
    )


def detect_offers(session: Session, settings: Settings, post_ids: Iterable[int], now: datetime) -> None:
    """Rules for newly extracted posts. Backfill posts are only a baseline."""
    session.flush()
    posts = session.scalars(
        select(Post).where(Post.id.in_(list(post_ids)), Post.backfill.is_(False)).order_by(Post.published_at)
    ).all()
    for post in posts:
        offers = session.scalars(
            select(Offer).join(Competitor, Competitor.id == Offer.competitor_id)
            .where(Offer.post_id == post.id, Offer.content_hash == post.content_hash, usable_offers(),
                   Competitor.is_own.is_(False))
            .options(joinedload(Offer.competitor), joinedload(Offer.post))
        ).all()
        by_key: dict[str, list[Offer]] = {}
        for offer in offers:
            by_key.setdefault(offer.product_key, []).append(offer)
        for group in by_key.values():
            priced = representative(group)
            if priced:
                _detect_price_change(session, settings, priced, now)
                _detect_cheaper(session, settings, priced, now)
            _detect_new_product(session, priced or group[0], now)
            promo = next((offer for offer in group if offer.is_promo), None)
            if promo:
                _detect_promo(session, promo, now)


def latest_offers(session: Session, product_key: str) -> list[Offer]:
    """The current verified price of a product at every competitor (our own channel excluded)."""
    result = []
    competitor_ids = session.scalars(
        select(Offer.competitor_id).join(Competitor, Competitor.id == Offer.competitor_id)
        .where(Offer.product_key == product_key, usable_offers(), Offer.price.is_not(None),
               Competitor.is_own.is_(False)).distinct()
    ).all()
    for competitor_id in sorted(competitor_ids):
        base = select(Offer).where(
            Offer.competitor_id == competitor_id, Offer.product_key == product_key, usable_offers(),
            Offer.price.is_not(None),
        ).options(joinedload(Offer.competitor), joinedload(Offer.post))
        last = session.scalar(base.order_by(Offer.observed_at.desc(), Offer.id.desc()).limit(1))
        if last:
            result.append(representative(session.scalars(base.where(
                Offer.post_id == last.post_id, Offer.content_hash == last.content_hash,
                Offer.observed_at == last.observed_at))))
    return result


def detect_cheaper_now(session: Session, settings: Settings, now: datetime, own_product_id: Optional[int] = None) -> None:
    """Re-check current prices after a match was confirmed or our prices were updated."""
    query = select(ProductMatch.competitor_product_key).where(ProductMatch.confirmed.is_(True))
    if own_product_id is not None:
        query = query.where(ProductMatch.own_product_id == own_product_id)
    for key in session.scalars(query.distinct()).all():
        for offer in latest_offers(session, key):
            _detect_cheaper(session, settings, offer, now)


def detect_channel_activity(session: Session, settings: Settings, source: Source, now: datetime) -> None:
    """Posting bursts and unusually popular posts of one channel."""
    if source.competitor.is_own:
        return
    name = esc(source.competitor.name)
    link = f"https://t.me/{source.handle}"
    day_ago = now - timedelta(days=1)
    base_start = day_ago - timedelta(days=ACTIVITY_BASE_DAYS)

    def count(start: datetime, end: datetime) -> int:
        return session.scalar(select(func.count()).select_from(Post).where(
            Post.source_id == source.id, Post.published_at > start, Post.published_at <= end)) or 0

    oldest = session.scalar(select(func.min(Post.published_at)).where(Post.source_id == source.id))
    if oldest and oldest <= base_start + timedelta(days=1):  # enough history for an average
        recent = count(day_ago, now)
        average = count(base_start, day_ago) / ACTIVITY_BASE_DAYS
        if recent >= MIN_ACTIVITY_POSTS and recent + _EPS >= FACTOR * average:
            create_alert(
                session, kind="activity", severity="info", now=now,
                text=f"<b>🔥 Faollik keskin oshdi — {name}</b>\n24 soatda {recent} ta post "
                     f"(odatda kuniga {average:.1f} ta)\nManba: {link}",
                dedupe_key=f"activity:{source.id}:{now.astimezone(settings.tz).date().isoformat()}",
                payload={"recent": recent, "average": round(average, 2)},
            )

    posts = session.scalars(select(Post).where(
        Post.source_id == source.id, Post.views.is_not(None), Post.published_at > now - HOT_BASE)).all()
    total = sum(post.views for post in posts)
    if len(posts) <= MIN_HOT_SAMPLE:
        return
    for post in posts:
        if post.backfill or post.published_at <= now - HOT_RECENT:
            continue
        average = (total - post.views) / (len(posts) - 1)
        if average > 0 and post.views + _EPS >= FACTOR * average:
            snippet = esc(" ".join(post.text.split())[:120])
            numbers = f"{post.views:,} (o'rtacha {average:,.0f})".replace(",", " ")
            lines = [f"<b>🚀 Post juda yaxshi ketdi — {name}</b>", snippet, f"Ko'rishlar: {numbers}", f"Manba: {post.url}"]
            create_alert(
                session, kind="hot_post", severity="info", now=now, text="\n".join(filter(None, lines)),
                dedupe_key=f"hot:{post.id}", payload={"views": post.views, "average": round(average)},
            )
