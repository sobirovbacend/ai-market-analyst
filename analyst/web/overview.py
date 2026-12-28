"""Data for the home page. Read only, never calls Claude or Telegram."""

from __future__ import annotations

import html
import re
from datetime import datetime, time
from typing import Any, Optional

from sqlalchemy import func, select

from ..config import Settings
from ..db import Alert, Database, LlmUsage, Offer, OwnProduct, PostImage, ProductMatch, Source, get_time_state
from ..extract import queue_size
from ..quality import REVIEW

CHANGE_KINDS = ("price_change", "cheaper", "new_product", "promo", "activity", "hot_post")
FEED_LIMIT = 20
_TAG_RE = re.compile(r"</?[a-z]+>")
_SOURCE_RE = re.compile(r"^Manba: (https://t\.me/\S+)$")
_LEADING_SYMBOLS_RE = re.compile(r"^[^\w]+")


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() if value else None


def change_item(alert: Alert) -> dict[str, Any]:
    """An alert as plain text for the feed: Telegram markup and emoji removed."""
    lines = [html.unescape(_TAG_RE.sub("", line)).strip() for line in alert.text.split("\n")]
    url, details = None, []
    for line in lines[1:]:
        found = _SOURCE_RE.match(line)
        if found:
            url = found[1]
        elif line:
            details.append(line)
    title, _, competitor = _LEADING_SYMBOLS_RE.sub("", lines[0]).partition(" — ")
    percent = (alert.payload or {}).get("percent")
    return {"id": alert.id, "kind": alert.kind, "title": title, "competitor": competitor, "details": details,
            "percent": percent, "url": url, "created_at": _iso(alert.created_at)}


def overview(db: Database, settings: Settings, now: datetime) -> dict[str, Any]:
    day_start = datetime.combine(now.astimezone(settings.tz).date(), time(), settings.tz)
    with db.session() as session:
        def count(model: Any, *where: Any) -> int:
            return session.scalar(select(func.count()).select_from(model).where(*where)) or 0

        today = dict(session.execute(
            select(Alert.kind, func.count()).where(Alert.kind.in_(CHANGE_KINDS), Alert.retracted.is_(False), Alert.created_at >= day_start)
            .group_by(Alert.kind)).all())
        feed = session.scalars(select(Alert).where(Alert.kind.in_(CHANGE_KINDS), Alert.retracted.is_(False))
                               .order_by(Alert.created_at.desc(), Alert.id.desc()).limit(FEED_LIMIT)).all()
        paused = get_time_state(session, "llm_blocked_until")
        last_poll = get_time_state(session, "last_poll_at")
        return {
            "today": {kind: today.get(kind, 0) for kind in CHANGE_KINDS},
            "changes": [change_item(alert) for alert in feed],
            "pending_matches": count(
                ProductMatch, ProductMatch.confirmed.is_(False), ProductMatch.rejected.is_(False),
                ProductMatch.own_product_id.in_(select(OwnProduct.id).where(OwnProduct.archived.is_(False)))),
            "pending_prices": count(Offer, Offer.data_status == REVIEW, Offer.price.is_not(None)),
            "pending_images": count(PostImage, PostImage.status == "pending"),
            "own_products": count(OwnProduct, OwnProduct.archived.is_(False)),
            "channels": count(Source, Source.active.is_(True)),
            "channels_with_errors": count(Source, Source.active.is_(True), Source.last_error.is_not(None)),
            "queued_posts": queue_size(session),
            "last_poll_at": _iso(last_poll),
            "checked_today": bool(last_poll and last_poll >= day_start),
            "claude": {"used": count(LlmUsage, LlmUsage.created_at >= day_start), "limit": settings.max_llm_calls,
                       "paused_until": _iso(paused if paused and paused > now else None)},
            "timezone": settings.timezone,
        }
