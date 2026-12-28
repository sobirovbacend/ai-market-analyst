"""Alert storage and delivery: no duplicates, quiet hours, one digest for many."""

from __future__ import annotations

import html
import logging
from datetime import datetime
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .config import Settings
from .db import Alert, Database, get_state, set_state

log = logging.getLogger(__name__)
Send = Callable[[str], Awaitable[None]]
TELEGRAM_LIMIT = 4096


def alerts_enabled(session: Session) -> bool:
    return get_state(session, "alerts_enabled") != "0"


def set_alerts_enabled(session: Session, enabled: bool) -> None:
    set_state(session, "alerts_enabled", "1" if enabled else "0")


def create_alert(
    session: Session, *, kind: str, severity: str, text: str, dedupe_key: str, now: datetime,
    payload: Optional[dict[str, Any]] = None, system: bool = False,
) -> bool:
    """Store an alert once per ``dedupe_key``. ``text`` is Telegram HTML."""
    if session.scalar(select(Alert.id).where(Alert.dedupe_key == dedupe_key)):
        return False
    # System problems are always delivered, even when market alerts are off.
    muted = not system and not alerts_enabled(session)
    session.add(Alert(
        kind=kind, severity=severity, text=text, dedupe_key=dedupe_key, payload=payload or {},
        created_at=now, suppressed=muted,
    ))
    session.flush()
    return True


def in_quiet_hours(settings: Settings, now: datetime) -> bool:
    if not settings.quiet_hours:
        return False
    start, end = settings.quiet_hours
    current = now.astimezone(settings.tz).time()
    return start <= current < end if start <= end else current >= start or current < end


def _length(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2  # Telegram counts UTF-16 units


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split at line breaks. Every line has balanced HTML tags, so parts stay valid."""
    parts: list[str] = []
    current = ""
    for line in text.split("\n"):
        if _length(line) > limit:
            # Tags cannot be cut safely: fall back to plain text for this one line.
            plain = html.unescape(_strip_tags(line))
            step = limit // 12  # escaping may lengthen, emoji count twice
            pieces = [html.escape(plain[i:i + step], quote=False) for i in range(0, len(plain), step)]
        else:
            pieces = [line]
        for piece in pieces:
            candidate = f"{current}\n{piece}" if current else piece
            if _length(candidate) > limit:
                parts.append(current)
                current = piece
            else:
                current = candidate
    if current.strip():
        parts.append(current)
    return [part for part in parts if part.strip()]


def _strip_tags(text: str) -> str:
    import re

    return re.sub(r"</?(?:b|i|a|code)(?:\s[^>]*)?>", "", text)


async def deliver_alerts(db: Database, settings: Settings, send: Send, now: datetime) -> int:
    """Send pending alerts. ``info`` ones wait for the morning during quiet hours.

    Alerts are marked as sent before sending, so a crash can never produce a
    duplicate; a failed send puts them back.
    """
    delivered = 0
    severities = ["important"] if in_quiet_hours(settings, now) else ["important", "info"]
    for severity in severities:
        with db.session() as session:
            alerts = list(session.scalars(
                select(Alert)
                .where(Alert.sent_at.is_(None), Alert.suppressed.is_(False),
                       Alert.retracted.is_(False), Alert.severity == severity)
                .order_by(Alert.id)
            ))
            ids = [alert.id for alert in alerts]
            texts = [alert.text for alert in alerts]
            session.execute(update(Alert).where(Alert.id.in_(ids)).values(sent_at=now))
        if not ids:
            continue
        if len(texts) == 1:
            body = texts[0]
        else:
            title = "🚨 Muhim ogohlantirishlar" if severity == "important" else "🗞 Yangiliklar"
            body = f"<b>{title}: {len(texts)} ta</b>\n\n" + "\n\n".join(texts)
        parts = split_message(body)
        sent_any = False
        try:
            for part in parts:
                await send(part)
                sent_any = True
        except Exception as exc:
            log.error("Alert delivery failed: %s", type(exc).__name__)
            if not sent_any:
                with db.session() as session:
                    session.execute(update(Alert).where(Alert.id.in_(ids)).values(sent_at=None))
            return delivered
        delivered += len(ids)
    return delivered
