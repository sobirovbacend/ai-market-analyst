"""Error tracking: everything goes to ErrorEvent, the owner hears about each problem at most hourly."""

from __future__ import annotations

import html
import logging
import logging.handlers
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from sqlalchemy import select

from .alerts import create_alert
from .config import Settings
from .db import Database, ErrorEvent, utcnow

log = logging.getLogger(__name__)
REPEAT_AFTER = timedelta(hours=1)


class Health:
    def __init__(self, db: Database, settings: Settings, clock: Callable[[], datetime] = utcnow) -> None:
        self.db = db
        self.settings = settings
        self.clock = clock

    def error(self, component: str, message: str, owner_text: Optional[str] = None) -> None:
        """Record a problem. Never raises: error handling must not break the caller."""
        try:
            message = self.settings.redact(message)[:1000]
            now = self.clock()
            log.error("%s: %s", component, message)
            with self.db.session() as session:
                recent = session.scalar(
                    select(ErrorEvent.id).where(
                        ErrorEvent.component == component, ErrorEvent.message == message,
                        ErrorEvent.notified.is_(True), ErrorEvent.created_at > now - REPEAT_AFTER,
                    ).limit(1)
                )
                event = ErrorEvent(component=component, message=message, created_at=now, notified=recent is None)
                session.add(event)
                session.flush()
                if recent is None:
                    text = owner_text or f"⚠️ Tizim xatosi ({html.escape(component)}): {html.escape(message[:300])}"
                    create_alert(
                        session, kind="system", severity="important", text=self.settings.redact(text),
                        dedupe_key=f"error:{event.id}", now=now, system=True,
                    )
        except Exception:
            log.exception("Could not record an error event")

    def notice(self, kind: str, key: str, text: str) -> None:
        """A one-time system message (budget used up, limit pause)."""
        try:
            with self.db.session() as session:
                create_alert(
                    session, kind=kind, severity="important", text=html.escape(text, quote=False),
                    dedupe_key=key, now=self.clock(), system=True,
                )
        except Exception:
            log.exception("Could not store a notice")


class RedactingFormatter(logging.Formatter):
    """Redacts the final text, so tracebacks are covered as well."""

    def __init__(self, redact: Callable[[str], str]) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self._redact = redact

    def format(self, record: logging.LogRecord) -> str:
        return self._redact(super().format(record))


def setup_logging(settings: Settings, log_file: Optional[Path]) -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    path = log_file or settings.data_dir / "analyst.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    # 3 files of 5 MB in total.
    handlers: list[logging.Handler] = [
        logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=2, encoding="utf-8")
    ]
    if sys.stderr is not None:  # None under pythonw.exe
        handlers.append(logging.StreamHandler())
    for handler in handlers:
        handler.setFormatter(RedactingFormatter(settings.redact))
        root.addHandler(handler)
    for noisy in ("telethon", "aiogram.event", "apscheduler", "matplotlib"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
