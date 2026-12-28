"""Numbers for the website and the Excel export. Every figure is computed here, never by AI."""

from __future__ import annotations

import io
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Optional

from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, joinedload

from .attributes import CONDITION_NAMES, missing_attributes, required_attributes
from .config import Settings
from .db import Competitor, Offer, OwnPrice, OwnProduct, OwnProductImage, Post, PostImage, ProductMatch, Source
from .images import GOOD_SIDE, own_photos, post_photos
from .normalize import GENERAL_KEY
from .quality import (
    CONFIRMED, MIN_CONFIDENCE, REJECTED, REVIEW, Listing, Market, MarketSummary, is_stale, local_day,
    usable_offers,
)

PERIOD_DAYS = 30
TOP_POSTS = 5
MAX_ROWS = 50
TOP_MODELS = 10
_SIZE = re.compile(r"\s*\b\d+\s*(?:gb|tb)\b", re.IGNORECASE)


def iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def _round(value: Optional[float], digits: int = 2) -> Optional[float]:
    return None if value is None else round(value, digits)


def product_data(own: OwnProduct) -> dict[str, Any]:
    return {
        "id": own.id, "name": own.name, "category": own.category, "price": own.price, "currency": own.currency,
        "storage": own.storage, "condition": own.condition, "color": own.color, "cost": own.cost, "url": own.url,
        "archived": own.archived, "updated_at": iso(own.updated_at),
        "missing": missing_attributes(own.category, own.product_key, own.storage, own.condition),
    }


def summary_data(summary: MarketSummary) -> dict[str, Any]:
    return {"count": summary.count, "competitors": summary.competitors, "low": _round(summary.low),
            "median": _round(summary.median), "high": _round(summary.high), "enough": summary.enough,
            "percent": _round(summary.percent, 1)}


def offer_data(offer: Offer) -> dict[str, Any]:
    return {
        "id": offer.id, "name": offer.name_raw, "competitor": offer.competitor.name, "competitor_id": offer.competitor_id,
        "price": offer.price, "currency": offer.currency, "price_from": offer.price_from, "storage": offer.storage,
        "condition": offer.condition, "color": offer.color, "observed_at": iso(offer.observed_at), "url": offer.post.url,
        "status": offer.data_status, "approved": offer.approved,
    }


def listing_data(item: Listing) -> dict[str, Any]:
    converted = item.converted
    return offer_data(item.offer) | {
        "converted": _round(converted.amount) if converted else None,
        "rate": converted.rate if converted else None,
        "rate_date": converted.rate_date.isoformat() if converted and converted.rate_date else None,
        "used": item.used, "historic": item.historic, "reasons": item.reasons,
    }


# --- our products -------------------------------------------------------------------------


def product_list(session: Session, settings: Settings, now: datetime, *, query: str = "", category: str = "",
                 archived: bool = False, page: int = 1, size: int = MAX_ROWS) -> dict[str, Any]:
    where = [OwnProduct.archived.is_(archived)]
    if category:
        where.append(OwnProduct.category == category)
    for word in query.split()[:8]:
        escaped = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append(or_(OwnProduct.name.ilike(f"%{escaped}%", escape="\\"),
                         OwnProduct.product_key.ilike(f"%{escaped}%", escape="\\")))
    total = session.scalar(select(func.count()).select_from(OwnProduct).where(*where)) or 0
    rows = session.scalars(select(OwnProduct).where(*where).order_by(OwnProduct.name, OwnProduct.id)
                           .limit(size).offset((page - 1) * size)).all()
    market = Market(session, settings, now)
    photos = own_photos(session, {own.id for own in rows})
    categories = session.scalars(select(OwnProduct.category).where(OwnProduct.archived.is_(archived))
                                 .distinct().order_by(OwnProduct.category)).all()
    return {"items": [product_data(own) | {"market": summary_data(market.summary(own)),
                                            "image": photos[own.id][0].id if own.id in photos else None}
                      for own in rows],
            "total": total, "page": page, "size": size, "categories": [name for name in categories if name]}


def match_names(session: Session, keys: set[str]) -> dict[str, tuple[str, Optional[str]]]:
    """Competitor key -> (name as written, link to the newest post)."""
    rows = session.execute(select(Offer.product_key, Offer.name_raw, Post.url).join(Post, Post.id == Offer.post_id)
                           .where(Offer.product_key.in_(keys)).order_by(Offer.id)).all()
    return {key: (name, url) for key, name, url in rows}


def newest_posts(session: Session, keys: set[str]) -> dict[str, int]:
    """Competitor key -> its newest post that has a stored photo."""
    rows = session.execute(select(Offer.product_key, Offer.post_id).where(
        Offer.product_key.in_(keys), Offer.post_id.in_(select(PostImage.post_id).where(PostImage.status == "ready")))
        .order_by(Offer.observed_at, Offer.id)).all()
    return {key: post_id for key, post_id in rows}


def product_detail(session: Session, settings: Settings, now: datetime, product_id: int) -> Optional[dict[str, Any]]:
    own = session.get(OwnProduct, product_id)
    if own is None:
        return None
    market = Market(session, settings, now)
    listings = market.listings(own)
    trend = market.trend(own, listings)
    same = select(OwnProduct.id).where(OwnProduct.product_key == own.product_key)
    matches = session.scalars(select(ProductMatch).where(
        ProductMatch.own_product_id.in_(same), ProductMatch.rejected.is_(False)).order_by(ProductMatch.id)).all()
    names = match_names(session, {match.competitor_product_key for match in matches})
    history = session.scalars(select(OwnPrice).where(OwnPrice.own_product_id == own.id).order_by(OwnPrice.since)).all()
    photos = post_photos(session, {item.offer.post_id for item in listings[:200]})
    margin = own.price - own.cost if own.price and own.cost else None
    return {
        "product": product_data(own),
        "market": summary_data(market.summary(own, listings)),
        "listings": [listing_data(item) | {"images": photos.get(item.offer.post_id, [])} for item in listings[:200]],
        "trend": {"percent": _round(trend.percent, 1), "days": trend.days, "count": trend.count} if trend else None,
        "own_history": [{"price": row.price, "currency": row.currency, "since": iso(row.since)} for row in history],
        "margin": {"amount": _round(margin), "percent": _round(margin / own.price * 100, 1)} if margin is not None else None,
        "matches": [{"id": m.id, "name": names.get(m.competitor_product_key, (m.competitor_product_key, None))[0],
                     "url": names.get(m.competitor_product_key, ("", None))[1], "confirmed": m.confirmed}
                    for m in matches],
        "images": [image_data(image) for image in own_photos(session, {own.id}).get(own.id, [])],
        "rules": rules(settings),
    }


def image_data(image: OwnProductImage) -> dict[str, Any]:
    return {"id": image.id, "angle": image.angle, "color": image.color, "width": image.width, "height": image.height,
            "small": min(image.width, image.height) < GOOD_SIDE}


def rules(settings: Settings) -> dict[str, Any]:
    return {"stale_days": settings.stale_days, "suspicious_percent": settings.suspicious_percent,
            "min_prices": settings.min_market_prices, "min_competitors": settings.min_market_competitors}


# --- the analytics page ----------------------------------------------------------------------


def _price_map(own: OwnProduct, listings: list[Listing]) -> Optional[dict[str, Any]]:
    """Every comparable price as a distance from the cheapest one, so products of any price share one axis."""
    used = sorted((item for item in listings if item.used), key=lambda item: item.converted.amount)
    if not used or not own.price:
        return None
    low = used[0].converted.amount

    def distance(amount: float) -> float:
        return round((amount / low - 1) * 100, 1)

    return {"gap": round(own.price - low, 2), "percent_from_low": distance(own.price),
            "prices": [{"id": item.offer.id, "amount": _round(item.converted.amount), "percent": distance(item.converted.amount),
                        "competitor": item.offer.competitor.name, "url": item.offer.post.url,
                        "observed_at": iso(item.offer.observed_at)} for item in used]}


def _positions(market: Market) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """(products with a reliable market median, products without one and why, products with any comparable price)."""
    ready, waiting, compared = [], [], []
    for own in market.own_products():
        listings = market.listings(own)
        summary = market.summary(own, listings)
        row = {"id": own.id, "name": own.name, "condition": own.condition, "price": own.price, "currency": own.currency,
               "market": summary_data(summary)}
        if prices := _price_map(own, listings):
            compared.append(row | prices)
        if summary.enough and own.price:
            ready.append(row)
            continue
        missing = missing_attributes(own.category, own.product_key, own.storage, own.condition)
        if missing:
            reason = "missing"
        elif not market.keys.get(own.product_key):
            reason = "no_match"
        else:
            reason = "few_prices"
        waiting.append(row | {"reason": reason, "missing": missing})
    ready.sort(key=lambda row: -row["market"]["percent"])
    compared.sort(key=lambda row: -row["percent_from_low"])
    return ready, waiting, compared


def _models(offers: list[Offer], own_keys: set[str]) -> dict[str, Any]:
    """The models competitors advertise most, all storage sizes together; a repost counts once."""
    groups: dict[str, list[Offer]] = defaultdict(list)
    for offer in offers:
        groups[_SIZE.sub("", offer.product_key).strip()].append(offer)
    ours = {_SIZE.sub("", key).strip() for key in own_keys}
    rows = []
    for key, items in groups.items():
        priced = [item for item in items if item.price and item.currency and not item.price_from]
        currency = Counter(item.currency for item in priced).most_common(1)[0][0] if priced else None
        amounts = [item.price for item in priced if item.currency == currency]
        names = Counter(_SIZE.sub("", item.name_raw).strip(" /,") or item.name_raw for item in reversed(items))
        rows.append({"name": names.most_common(1)[0][0],
                     "posts": len({(item.competitor_id, item.content_hash) for item in items}), "ours": key in ours,
                     "low": min(amounts, default=None), "high": max(amounts, default=None), "currency": currency})
    rows.sort(key=lambda row: (-row["posts"], row["name"]))
    return {"items": rows[:TOP_MODELS], "total": len(rows), "since": iso(offers[0].observed_at) if offers else None}


def _daily_posts(session: Session, settings: Settings, now: datetime) -> list[dict[str, Any]]:
    """Posts of competitors on each of the last days, quiet days included."""
    today = local_day(now, settings)
    days = [today - timedelta(days=back) for back in range(PERIOD_DAYS - 1, -1, -1)]
    times = session.scalars(select(Post.published_at).join(Source).join(Competitor).where(
        Post.published_at >= now - timedelta(days=PERIOD_DAYS + 1), Source.active.is_(True), Competitor.is_own.is_(False)))
    counts = Counter(local_day(when, settings) for when in times)
    return [{"day": day.isoformat(), "posts": counts[day]} for day in days]


def _assortment(session: Session, settings: Settings, now: datetime) -> dict[str, Any]:
    since = now - timedelta(days=PERIOD_DAYS)
    offers = session.scalars(
        select(Offer).join(Competitor, Competitor.id == Offer.competitor_id).where(
            usable_offers(), Offer.observed_at >= since, Competitor.is_own.is_(False), Offer.product_key != GENERAL_KEY)
        .options(joinedload(Offer.competitor), joinedload(Offer.post)).order_by(Offer.observed_at, Offer.id)).all()
    groups: dict[str, list[Offer]] = defaultdict(list)
    colors: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for offer in offers:
        groups[offer.product_key].append(offer)
        if offer.color and "," not in offer.color:
            colors[offer.color]["posts"].add(offer.content_hash)
            colors[offer.color]["competitors"].add(offer.competitor.name)
    own = {row.product_key: row for row in session.scalars(select(OwnProduct).where(OwnProduct.archived.is_(False)))}
    links = session.execute(select(ProductMatch.competitor_product_key, OwnProduct.product_key, ProductMatch.confirmed)
                            .join(OwnProduct, OwnProduct.id == ProductMatch.own_product_id)
                            .where(ProductMatch.rejected.is_(False), OwnProduct.archived.is_(False))).all()
    matched = {key for key, _, _ in links} | set(own)
    seen_ours = {own_key for key, own_key, confirmed in links if confirmed and key in groups}
    missing = []
    for key, items in groups.items():
        if key in matched:
            continue
        priced = [item for item in items if item.price and not item.price_from and not is_stale(item, settings, now)]
        newest = priced[-1] if priced else None
        missing.append({
            "name": items[-1].name_raw, "competitors": sorted({item.competitor.name for item in items}),
            "posts": len({item.content_hash for item in items}), "url": (newest or items[-1]).post.url,
            "price": newest.price if newest else None, "currency": newest.currency if newest else None,
            "condition": newest.condition if newest else "", "observed_at": iso((newest or items[-1]).observed_at)})
    missing.sort(key=lambda row: (-len(row["competitors"]), -row["posts"], row["name"]))
    return {
        "missing": missing[:MAX_ROWS], "missing_total": len(missing),
        "models": _models(offers, matched),
        "only_ours": [{"id": row.id, "name": row.name} for key, row in sorted(own.items()) if key not in seen_ours][:MAX_ROWS]
        if groups else [],
        "colors": sorted(({"color": name, "posts": len(data["posts"]), "competitors": len(data["competitors"])}
                          for name, data in colors.items()), key=lambda row: (-row["posts"], row["color"])),
    }


def _activity(session: Session, now: datetime) -> list[dict[str, Any]]:
    since = now - timedelta(days=PERIOD_DAYS)
    result = []
    for source in session.scalars(select(Source).join(Competitor).where(Source.active.is_(True))
                                  .options(joinedload(Source.competitor)).order_by(Competitor.is_own, Source.id)):
        posts = session.scalars(select(Post).where(Post.source_id == source.id, Post.published_at >= since)).all()
        views = [post.views for post in posts if post.views is not None]
        promos = session.scalar(select(func.count(func.distinct(Offer.post_id))).join(Post, Post.id == Offer.post_id).where(
            Post.source_id == source.id, Offer.is_promo.is_(True), usable_offers(), Offer.observed_at >= since)) or 0
        result.append({"id": source.id, "name": source.competitor.name, "is_own": source.competitor.is_own,
                       "posts": len(posts), "average_views": round(sum(views) / len(views)) if views else None,
                       "promo_posts": promos})
    return result


def _top_posts(session: Session, now: datetime) -> list[dict[str, Any]]:
    posts = session.scalars(select(Post).join(Source).join(Competitor).where(
        Post.published_at >= now - timedelta(days=PERIOD_DAYS), Post.views.is_not(None), Source.active.is_(True),
        Competitor.is_own.is_(False)).options(joinedload(Post.source).joinedload(Source.competitor))
        .order_by(Post.views.desc(), Post.id).limit(TOP_POSTS)).all()
    return [{"competitor": post.source.competitor.name, "views": post.views, "url": post.url,
             "text": " ".join(post.text.split())[:120], "published_at": iso(post.published_at)} for post in posts]


def data_quality(session: Session, settings: Settings, now: datetime) -> dict[str, Any]:
    offers = session.scalars(select(Offer).join(Competitor, Competitor.id == Offer.competitor_id).where(
        Offer.price.is_not(None), Competitor.is_own.is_(False),
        Offer.observed_at >= now - timedelta(days=PERIOD_DAYS))).all()
    counts = {CONFIRMED: 0, REVIEW: 0, REJECTED: 0}
    stale = no_condition = no_storage = 0
    for offer in offers:
        status = offer.data_status
        if status == CONFIRMED and not (offer.approved or (offer.verified and offer.confidence >= MIN_CONFIDENCE)):
            status = REVIEW
        counts[status] += 1
        if status != CONFIRMED:
            continue
        stale += is_stale(offer, settings, now)
        no_condition += not offer.condition
        no_storage += "storage" in required_attributes(offer.category, offer.product_key) and not offer.storage
    decided = session.scalars(select(ProductMatch).where(
        or_(ProductMatch.decided_at.is_not(None), ProductMatch.confirmed.is_(True)))).all()
    right = sum(match.confirmed for match in decided)
    own = session.scalars(select(OwnProduct).where(OwnProduct.archived.is_(False)).order_by(OwnProduct.name)).all()
    incomplete = [{"id": p.id, "name": p.name, "missing": missing} for p in own
                  if (missing := missing_attributes(p.category, p.product_key, p.storage, p.condition))]
    pictured = set(session.scalars(select(OwnProductImage.own_product_id).distinct()))
    no_photo = [{"id": p.id, "name": p.name} for p in own if p.id not in pictured]
    return {"no_photo": no_photo[:MAX_ROWS], "no_photo_total": len(no_photo), "prices": len(offers), **counts, "stale": stale, "no_condition": no_condition, "no_storage": no_storage,
            "matches_decided": len(decided), "matches_right": right,
            "match_percent": round(right / len(decided) * 100) if decided else None,
            "incomplete": incomplete[:MAX_ROWS], "incomplete_total": len(incomplete)}


def analytics(session: Session, settings: Settings, now: datetime) -> dict[str, Any]:
    ready, waiting, compared = _positions(Market(session, settings, now))
    return {"positions": ready, "waiting": waiting, "compared": compared[:MAX_ROWS], "compared_total": len(compared),
            "cheapest_total": sum(row["gap"] < 0 for row in compared),
            "daily_posts": _daily_posts(session, settings, now), "assortment": _assortment(session, settings, now),
            "activity": _activity(session, now), "top_posts": _top_posts(session, now),
            "quality": data_quality(session, settings, now), "period_days": PERIOD_DAYS, "rules": rules(settings)}


# --- export ---------------------------------------------------------------------------------------


STATUS_NAMES = {CONFIRMED: "tasdiqlangan", REVIEW: "tekshirilmoqda", REJECTED: "rad etilgan"}


def export_excel(session: Session, settings: Settings, now: datetime) -> bytes:
    market = Market(session, settings, now)
    book = Workbook()

    def sheet(title: str, header: list[str], rows: list[list[Any]], widths: list[int]) -> None:
        page = book.create_sheet(title)
        for row in [header, *rows]:
            page.append(row)
        for cells in page.iter_rows(min_row=2):
            for cell in cells:
                if isinstance(cell.value, str):
                    cell.data_type = "s"  # text from a post must never become a formula
        for cell in page[1]:
            cell.font = Font(bold=True)
        for index, width in enumerate(widths):
            page.column_dimensions[chr(65 + index)].width = width
        page.freeze_panes = "A2"

    positions, prices = [], []
    for own in market.own_products():
        listings = market.listings(own)
        summary = market.summary(own, listings)
        positions.append([
            own.name, CONDITION_NAMES[own.condition], own.price, own.currency, _round(summary.low), _round(summary.median),
            _round(summary.high), _round(summary.percent, 1), summary.count, summary.competitors,
            "yetarli" if summary.enough else "ma'lumot yetarli emas"])
        for item in listings:
            offer = item.offer
            prices.append([
                own.name, offer.competitor.name, offer.name_raw, offer.price, offer.currency,
                _round(item.converted.amount) if item.converted else None, own.currency,
                item.converted.rate if item.converted else None,
                item.converted.rate_date if item.converted else None,
                CONDITION_NAMES[offer.condition], offer.color, local_day(offer.observed_at, settings), offer.post.url,
                STATUS_NAMES[offer.data_status], "ha" if item.used else "yo'q", "; ".join(item.reasons)])
    book.remove(book.active)
    sheet("Narx pozitsiyasi", ["Mahsulot", "Holati", "Bizning narx", "Valyuta", "Eng past", "Mediana", "Eng yuqori",
                               "Medianadan farq, %", "Narxlar soni", "Raqobatchilar soni", "Ma'lumot"],
          positions, [34, 16, 14, 9, 12, 12, 12, 18, 13, 18, 24])
    sheet("Raqobatchi narxlari", ["Bizning mahsulot", "Raqobatchi", "E'londagi nomi", "Narx", "Valyuta", "Bizning valyutada",
                                  "Valyuta", "Kurs", "Kurs sanasi", "Holati", "Rang", "E'lon sanasi", "Manba",
                                  "Ma'lumot holati", "Hisobga kirgan", "Sababi"],
          prices, [34, 20, 34, 12, 9, 18, 9, 10, 12, 16, 14, 13, 40, 16, 15, 44])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


