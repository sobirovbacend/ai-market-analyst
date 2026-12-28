"""What to charge: our price next to the cheapest comparable competitor price.

Everything here is arithmetic on confirmed prices. The suggestion is the nearest round price
below the cheapest competitor; it is never applied without the owner's click.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from .config import Settings
from .db import Competitor, Offer, OwnProduct, ProductMatch
from .images import own_photos, post_photos
from .normalize import GENERAL_KEY
from .analytics import iso, listing_data, match_names, offer_data, product_data
from .quality import Listing, Market, usable_offers

STEPS = {"USD": 5.0, "UZS": 10_000.0, "RUB": 100.0}
MAX_STEP_SHARE = 0.02  # a round step may not be more than 2% of the price
GROUPS = ("expensive", "question", "cheapest", "none")
GROUP_LIMIT = 100
OFFER_DAYS = 30
OFFER_PAGE = 50


def undercut(low: float, currency: str) -> float:
    """The nearest round price below ``low``: 375 -> 370, 499 -> 495, 9 000 000 -> 8 990 000."""
    step = STEPS.get(currency, 1.0)
    while step > low * MAX_STEP_SHARE:
        step /= 10
    return round((math.ceil(low / step - 1e-9) - 1) * step, 6)


def advise(own: OwnProduct, listings: list[Listing]) -> dict[str, Any]:
    """Compare with the cheapest usable price. ``listings`` must hold at least one."""
    used = [item for item in listings if item.used]
    low = min(item.converted.amount for item in used)
    target = undercut(low, own.currency)
    # The numbers are shown rounded to cents, so they are also compared that way.
    gap = None if own.price is None else round(own.price - low, 2)
    expensive = gap is None or gap >= 0
    loss = own.cost is not None and target <= own.cost
    return {
        "status": "expensive" if expensive else "cheapest",
        "gap": gap,
        "cheaper_count": sum(own.price is None or item.converted.amount < own.price for item in used),
        "suggested": None if loss or (not expensive and target <= own.price) else target,
        "loss": loss and expensive,
        "suggested_profit": None if own.cost is None or loss else round(target - own.cost, 2),
    }


def _match_list(session: Session) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Product key -> its unanswered and its rejected pairs."""
    rows = session.execute(
        select(OwnProduct.product_key, ProductMatch).join(OwnProduct, OwnProduct.id == ProductMatch.own_product_id)
        .where(ProductMatch.confirmed.is_(False)).order_by(ProductMatch.id)).all()
    names = match_names(session, {match.competitor_product_key for _, match in rows})
    result: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for key, match in rows:
        if match.competitor_product_key not in names:
            continue
        name, url = names[match.competitor_product_key]
        kinds = result.setdefault(key, {"pending": [], "rejected": []})
        kinds["rejected" if match.rejected else "pending"].append({"id": match.id, "name": name, "url": url})
    return result


def price_row(own: OwnProduct, listings: list[Listing], matches: dict[str, list[dict[str, Any]]],
              images: dict[int, list[int]]) -> dict[str, Any]:
    used = sorted((item for item in listings if item.used), key=lambda item: item.converted.amount)
    data = product_data(own)
    row: dict[str, Any] = {
        "product": data, "found": len(listings), "pending": matches.get("pending", []), "rejected": [], "advice": None, "skipped": None,
        "profit": round(own.price - own.cost, 2) if own.price and own.cost else None,
        "prices": [listing_data(item) | {"images": images.get(item.offer.post_id, [])} for item in used],
        "competitors": len({item.offer.competitor_id for item in used}),
    }
    if used:
        row["advice"] = advise(own, used)
        row["status"] = row["advice"]["status"]
    elif row["pending"] or (listings and data["missing"]):
        row["status"] = "question"
    else:
        row["status"] = "none"
        row["rejected"] = matches.get("rejected", [])
        if listings:  # there are prices, but none may be compared: show the newest one and why
            row["skipped"] = listing_data(listings[0]) | {"total": len(listings)}
    return row


def product_pricing(session: Session, own: OwnProduct, listings: list[Listing]) -> dict[str, Any]:
    matches = _match_list(session).get(own.product_key, {})
    return price_row(own, listings, matches, post_photos(session, {item.offer.post_id for item in listings if item.used}))


def pricing(session: Session, settings: Settings, now: datetime, query: str = "") -> dict[str, Any]:
    """All our products, grouped by what the owner has to do."""
    market = Market(session, settings, now)
    words = query.lower().split()[:8]
    products = [own for own in market.own_products()
                if all(word in own.name.lower() or word in own.product_key for word in words)]
    listings = {own.id: market.listings(own) for own in products}
    matches = _match_list(session)
    images = post_photos(session, {item.offer.post_id for items in listings.values() for item in items if item.used})
    photos = own_photos(session, {own.id for own in products})
    groups: dict[str, list[dict[str, Any]]] = {name: [] for name in GROUPS}
    for own in products:
        row = price_row(own, listings[own.id], matches.get(own.product_key, {}), images)
        row["image"] = photos[own.id][0].id if own.id in photos else None
        groups[row["status"]].append(row)

    def share(row: dict[str, Any]) -> float:
        price, gap = row["product"]["price"], row["advice"]["gap"]
        return -gap / price if price else -1.0

    groups["expensive"].sort(key=share)
    return {"total": len(products),
            "groups": [{"status": name, "total": len(rows), "items": rows[:GROUP_LIMIT]} for name, rows in groups.items()]}


def competitor_offers(session: Session, now: datetime, query: str = "", condition: str = "",
                      page: int = 1) -> dict[str, Any]:
    """What competitors sell now: every priced offer of the last month, newest first, reposts once."""
    where = [usable_offers(), Offer.price.is_not(None), Offer.product_key != GENERAL_KEY, Competitor.is_own.is_(False),
             Offer.observed_at > now - timedelta(days=OFFER_DAYS), or_(Offer.in_stock.is_(None), Offer.in_stock.is_(True))]
    if condition:
        where.append(Offer.condition == condition)
    offers = session.scalars(
        select(Offer).join(Competitor, Competitor.id == Offer.competitor_id).where(*where)
        .options(joinedload(Offer.competitor), joinedload(Offer.post))
        .order_by(Offer.observed_at.desc(), Offer.id.desc())).all()
    words = query.lower().split()[:8]
    seen, unique = set(), []
    for offer in offers:
        if offer.post.extracted and offer.content_hash != offer.post.content_hash:
            continue  # the post was edited and read again since
        same = (offer.competitor_id, offer.product_key, offer.price, offer.currency, offer.color, offer.condition)
        if same in seen or not all(word in offer.name_raw.lower() or word in offer.product_key for word in words):
            continue
        seen.add(same)
        unique.append(offer)
    shown = unique[(page - 1) * OFFER_PAGE:page * OFFER_PAGE]
    ours: dict[str, list[OwnProduct]] = {}
    for key, own in session.execute(
            select(ProductMatch.competitor_product_key, OwnProduct).join(OwnProduct, OwnProduct.id == ProductMatch.own_product_id)
            .where(ProductMatch.confirmed.is_(True), OwnProduct.archived.is_(False)).order_by(OwnProduct.id)):
        ours.setdefault(key, []).append(own)
    images = post_photos(session, {offer.post_id for offer in shown})

    def row(offer: Offer) -> dict[str, Any]:
        same = ours.get(offer.product_key, [])
        own = next((item for item in same if item.condition == offer.condition), same[0] if same else None)
        return offer_data(offer) | {
            "images": images.get(offer.post_id, []),
            "own": {"id": own.id, "name": own.name, "price": own.price, "currency": own.currency} if own else None}

    return {"items": [row(offer) for offer in shown], "total": len(unique), "page": page, "size": OFFER_PAGE,
            "days": OFFER_DAYS, "newest": iso(offers[0].observed_at) if offers else None}
