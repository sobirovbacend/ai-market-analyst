"""Application service: collecting, extraction, matching, reports and delivery.

The bot, the scheduler and the CLI all use this class. Each step catches its own
errors, so one broken channel or post never stops the rest.
"""

from __future__ import annotations

import asyncio
import html
import logging
import random
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any, Awaitable, Callable, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .alerts import deliver_alerts, split_message
from .charts import report_charts
from .collectors.base import Collector, CollectorError, RateLimited, RawPost, SessionInvalid, SourceInfo, SourceRejected
from .config import Settings
from .db import Competitor, Database, Post, PostImage, Report, Source, get_state, get_time_state, set_state, utcnow
from .detect import detect_channel_activity, detect_cheaper_now
from .extract import Extractor, ExtractResult, content_hash, queue_decision
from .health import Health
from .images import ImageRejected, ImageStore, expire, find_same, read_picture
from .llm import LLM, LLMAuthError, LLMError, LLMUnavailable
from .matching import Matcher
from .rates import Fetch, update_rates
from .reports import Reporter

log = logging.getLogger(__name__)
REFRESH_DAYS = 3
IMAGES_PER_CYCLE = 200
IMAGE_ATTEMPTS = 3
LOGIN_TEXT = (
    "🔑 Telegram sessiyasi ishlamayapti, kanallar tekshirilmayapti. "
    "Terminalda python -m analyst login ni qayta ishga tushiring, keyin dasturni qayta yoqing."
)


class AddError(Exception):
    """``str(exc)`` is Uzbek text for the owner."""


@dataclass
class PollResult:
    channels: int = 0
    new_posts: int = 0
    errors: list[str] = field(default_factory=list)
    stopped: bool = False


class Service:
    def __init__(
        self, db: Database, settings: Settings, collector: Collector, llm: LLM, health: Health, *,
        clock: Callable[[], datetime] = utcnow, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        fetch_rate: Optional[Fetch] = None,
    ) -> None:
        self._fetch_rate = fetch_rate  # None = no exchange rates (tests)
        self.db = db
        self.settings = settings
        self.collector = collector
        self.llm = llm
        self.health = health
        self.clock = clock
        self._sleep = sleep
        self.extractor = Extractor(db, settings, llm, clock)
        self.matcher = Matcher(db, settings, llm, clock)
        self.reporter = Reporter(db, settings, llm, clock, on_error=health.error)
        self.images = ImageStore(settings)
        self._collect_lock = asyncio.Lock()
        self._extract_lock = asyncio.Lock()
        self._deliver_lock = asyncio.Lock()
        self.schedule_lock = asyncio.Lock()

    # --- collecting ----------------------------------------------------------------

    def _store(self, source_id: int, posts: list[RawPost], *, backfill: bool) -> int:
        """Insert new posts and refresh known ones. Returns the number of new posts."""
        now = self.clock()
        added = 0
        with self.db.session() as session:
            source = session.get(Source, source_id)
            known = {
                post.external_id: post for post in session.scalars(select(Post).where(
                    Post.source_id == source_id, Post.external_id.in_([p.external_id for p in posts])))
            }
            for raw in posts:
                digest = content_hash(raw.text)
                post = known.get(raw.external_id)
                if post is None:
                    queued, extracted = queue_decision(self.settings, raw.text, raw.published_at, now, backfill)
                    session.add(Post(
                        source_id=source_id, external_id=raw.external_id, url=raw.url, published_at=raw.published_at,
                        text=raw.text, media=raw.media, views=raw.views, forwards=raw.forwards,
                        reactions=raw.reactions, content_hash=digest, edited_at=raw.edited_at,
                        queued=queued, extracted=extracted, backfill=backfill,
                    ))
                    added += 1
                else:
                    post.views, post.forwards, post.reactions = raw.views, raw.forwards, raw.reactions
                    if digest != post.content_hash:
                        post.text, post.content_hash = raw.text, digest
                        post.edited_at = raw.edited_at or now
                        # A later edit is news even if the post was first collected as history.
                        post.backfill = False
                        post.extract_attempts = 0
                        post.queued, post.extracted = queue_decision(
                            self.settings, raw.text, post.published_at, now, False)
                source.last_seen_id = max(source.last_seen_id, raw.last_id)
            session.flush()
            self._queue_images(session, source_id, posts, now)
        return added

    def _queue_images(self, session: Session, source_id: int, posts: list[RawPost], now: datetime) -> None:
        recent = {raw.external_id: raw for raw in posts
                  if raw.photos and raw.published_at > now - timedelta(days=self.settings.image_days)}
        rows = session.scalars(select(Post).where(Post.source_id == source_id, Post.external_id.in_(recent))).all()
        known = {(post_id, photo) for post_id, photo in session.execute(
            select(PostImage.post_id, PostImage.external_id).where(PostImage.post_id.in_([row.id for row in rows])))}
        for row in rows:
            for photo in recent[row.external_id].photos:
                if (row.id, photo) not in known:
                    session.add(PostImage(post_id=row.id, external_id=photo))

    def _update_identity(self, source_id: int, info: SourceInfo) -> None:
        with self.db.session() as session:
            source = session.get(Source, source_id)
            old = source.handle
            source.handle, source.title, source.access_key = info.handle, info.title, info.access_key
            name = source.competitor.name
        if old.lower() != info.handle.lower():
            self.health.error(
                "collector", f"channel @{old} was renamed to @{info.handle}",
                f"ℹ️ {html.escape(name)}: kanal nomi o'zgardi, @{old} → @{info.handle}. Kuzatuv davom etadi.")

    async def _identity(self, source: Source) -> SourceInfo:
        try:
            return await self.collector.refresh(source)
        except (SessionInvalid, RateLimited):
            raise
        except CollectorError:
            # The stored access key belongs to one account: after a new login look the name up once more.
            try:
                info = await self.collector.resolve(source.handle)
            except SourceRejected:
                raise CollectorError("channel is closed, renamed or deleted") from None
            if info.external_id != source.external_id:
                raise CollectorError("the username now belongs to another channel") from None
            return info

    async def _collect_source(self, source: Source, *, history_days: Optional[int] = None) -> int:
        info = await self._identity(source)
        self._update_identity(source.id, info)
        source.handle, source.access_key = info.handle, info.access_key
        now = self.clock()
        added = 0
        if history_days is not None or source.last_seen_id == 0:
            since = now - timedelta(days=history_days or self.settings.backfill_days)
            # A channel that was silent until now: its first posts are news, not history.
            history = history_days is not None or source.last_polled_at is None
            added += self._store(source.id, await self.collector.fetch_since(source, since), backfill=history)
        else:
            added += self._store(source.id, await self.collector.fetch_new(source), backfill=False)
            # Edits and view counts of recent posts.
            # The first time also older ones: posts collected before photos were supported.
            photos_key = f"images_queued:{source.id}"
            with self.db.session() as session:
                days = REFRESH_DAYS if get_state(session, photos_key) else max(REFRESH_DAYS, self.settings.image_days)
            recent = await self.collector.fetch_since(source, now - timedelta(days=days))
            added += self._store(source.id, recent, backfill=False)
            with self.db.session() as session:
                set_state(session, photos_key, "1")
        with self.db.session() as session:
            row = session.get(Source, source.id)
            row.last_polled_at, row.last_error = self.clock(), None
            session.flush()
            detect_channel_activity(session, self.settings, row, self.clock())
        return added

    def _stop_collecting(self, exc: CollectorError) -> None:
        if isinstance(exc, SessionInvalid):
            self.health.error("collector", f"session invalid: {exc}", LOGIN_TEXT)
            return
        now = self.clock()
        tomorrow = datetime.combine(
            now.astimezone(self.settings.tz).date() + timedelta(days=1), time(), self.settings.tz)
        until = max(tomorrow, now + timedelta(seconds=exc.seconds))  # type: ignore[attr-defined]
        with self.db.session() as session:
            set_state(session, "collect_blocked_until", until.isoformat())
        self.health.error(
            "collector", str(exc),
            "⏳ Telegram uzoq kutishni so'radi. Kanallarni tekshirish "
            f"{until.astimezone(self.settings.tz):%d.%m %H:%M} gacha to'xtatildi.")

    def collecting_blocked_until(self) -> Optional[datetime]:
        with self.db.session() as session:
            until = get_time_state(session, "collect_blocked_until")
        return until if until and until > self.clock() else None

    async def poll(self) -> PollResult:
        """Check all active channels once."""
        result = PollResult()
        if self.collecting_blocked_until():
            result.stopped = True
            return result
        async with self._collect_lock:
            with self.db.session() as session:
                sources = session.scalars(
                    select(Source).where(Source.active.is_(True), Source.platform == self.collector.platform)
                    .order_by(Source.id)).all()
                set_state(session, "last_poll_at", self.clock().isoformat())
            for index, source in enumerate(sources):
                if index:
                    await self._sleep(random.uniform(3, 8))
                try:
                    result.new_posts += await self._collect_source(source)
                    result.channels += 1
                except (SessionInvalid, RateLimited) as exc:
                    self._stop_collecting(exc)
                    result.errors.append(str(exc))
                    result.stopped = True
                    break
                except Exception as exc:
                    message = str(exc) if isinstance(exc, CollectorError) else f"{type(exc).__name__}"
                    if not isinstance(exc, CollectorError):
                        log.exception("Unexpected error while polling a channel")
                    result.errors.append(f"@{source.handle}: {message}")
                    with self.db.session() as session:
                        session.get(Source, source.id).last_error = message
                    self.health.error(
                        "collector", f"@{source.handle}: {message}",
                        f"⚠️ @{html.escape(source.handle)} kanalini o'qib bo'lmadi: {html.escape(message)}. "
                        "Boshqa kanallar kuzatilmoqda.")
        return result

    async def fetch_images(self, limit: int = IMAGES_PER_CYCLE) -> int:
        """Download waiting photos, newest posts first. No Claude calls."""
        if self.collecting_blocked_until():
            return 0
        saved = 0
        async with self._collect_lock:
            with self.db.session() as session:
                expire(session, self.images, self.settings, self.clock())
                rows = session.execute(
                    select(PostImage.id, PostImage.external_id, PostImage.post_id, Post.source_id)
                    .join(Post, Post.id == PostImage.post_id).join(Source, Source.id == Post.source_id)
                    .where(PostImage.status == "pending", Source.active.is_(True),
                           Source.platform == self.collector.platform)
                    .order_by(Post.published_at.desc(), PostImage.external_id).limit(limit)).all()
                sources = {row.id: row for row in session.scalars(select(Source))}
            albums: dict[int, list[Any]] = {}
            for row in rows:
                albums.setdefault(row.post_id, []).append(row)
            for index, album in enumerate(albums.values()):
                if index:
                    await self._sleep(random.uniform(0.5, 1.5))
                try:
                    found = await self.collector.fetch_photos(sources[album[0].source_id], [r.external_id for r in album])
                except (SessionInvalid, RateLimited) as exc:
                    self._stop_collecting(exc)
                    break
                except CollectorError as exc:
                    log.warning("Photos of a post were not downloaded: %s", exc)
                    found = {}
                for row in album:
                    saved += await asyncio.to_thread(self._save_image, row.id, found.get(row.external_id))
        return saved

    def _save_image(self, image_id: int, content: Optional[bytes]) -> bool:
        with self.db.session() as session:
            image = session.get(PostImage, image_id)
            image.attempts += 1
            if content is None:
                if image.attempts >= IMAGE_ATTEMPTS:
                    image.status = "failed"
                return False
            try:
                picture = read_picture(content)
            except ImageRejected as exc:
                log.warning("A post photo was refused: %s", exc)
                image.status = "failed"
                return False
            self.images.save(picture)
            image.duplicate_of = find_same(session, image, picture.phash)
            image.file, image.phash, image.status = picture.file, picture.phash, "ready"
            image.width, image.height = picture.width, picture.height
            return True

    async def add_channel(self, link: str, name: str, *, own: bool = False, days: Optional[int] = None) -> tuple[Source, int]:
        """Add (or re-activate) a channel and collect its history. No Claude calls here."""
        if self.collecting_blocked_until():
            raise AddError("Telegram vaqtincha cheklov qo'ygan, keyinroq urinib ko'ring.")
        async with self._collect_lock:
            try:
                info = await self.collector.resolve(link)
            except SourceRejected as exc:
                raise AddError(str(exc)) from None
            except (SessionInvalid, RateLimited) as exc:
                self._stop_collecting(exc)
                raise AddError("Telegram'ga ulanib bo'lmadi, tafsiloti alohida xabarda.") from None
            except CollectorError as exc:
                raise AddError(f"Kanalni o'qib bo'lmadi: {exc}") from None
            with self.db.session() as session:
                source = session.scalar(select(Source).where(
                    Source.platform == info.platform, Source.external_id == info.external_id))
                if source is None or not source.active:
                    active = session.scalar(select(func.count()).select_from(Source).where(Source.active.is_(True)))
                    if active >= self.settings.max_channels:
                        raise AddError(f"Kanallar soni chegarasiga yetdi ({self.settings.max_channels} ta). "
                                       "Avval /channels orqali bittasini o'chiring.")
                if source is None:
                    name = name.strip()[:200] or info.title
                    competitor = session.scalar(select(Competitor).where(Competitor.name == name))
                    if competitor is None:
                        competitor = Competitor(name=name, is_own=own, created_at=self.clock())
                        session.add(competitor)
                        session.flush()
                    elif competitor.is_own != own:
                        raise AddError("Bu nom boshqa turdagi kanal uchun band. Boshqa nom tanlang.")
                    source = Source(
                        competitor_id=competitor.id, platform=info.platform, handle=info.handle,
                        external_id=info.external_id, access_key=info.access_key, title=info.title)
                    session.add(source)
                    session.flush()
                source.active = True
            try:
                added = await self._collect_source(source, history_days=days or (
                    self.settings.backfill_days if source.last_seen_id == 0 else None))
            except (SessionInvalid, RateLimited) as exc:
                self._stop_collecting(exc)
                raise AddError("Kanal qo'shildi, lekin tarixi hozir yig'ilmadi. Keyinroq avtomatik yig'iladi.") from None
            except CollectorError as exc:
                raise AddError(f"Kanal qo'shildi, lekin o'qishda xato: {exc}") from None
            return source, added

    # --- Claude steps ------------------------------------------------------------------

    async def extract(self, limit: Optional[int] = None) -> ExtractResult:
        """Process the queue; problems are recorded and the posts stay queued."""
        async with self._extract_lock:
            try:
                return await self.extractor.run(limit)
            except LLMUnavailable as exc:
                log.info("Extraction postponed: %s", exc)
            except LLMAuthError as exc:
                self.health.error(
                    "claude", str(exc),
                    "🔑 Claude obuna tokenini qabul qilmadi. claude setup-token bilan yangi token oling, "
                    ".env faylini yangilang va dasturni qayta yoqing.")
            except LLMError as exc:
                self.health.error("claude", str(exc))
            except Exception as exc:
                log.exception("Extraction failed")
                self.health.error("extract", type(exc).__name__)
            return ExtractResult()

    async def update_rates(self) -> None:
        if self._fetch_rate is None:
            return
        try:
            if await update_rates(self.db, self.settings, self.clock(), self._fetch_rate):
                with self.db.session() as session:  # prices that could not be compared before
                    detect_cheaper_now(session, self.settings, self.clock())
        except Exception as exc:
            log.exception("Exchange rates failed")
            self.health.error("rates", type(exc).__name__)

    async def match(self) -> int:
        try:
            return await self.matcher.run()
        except LLMUnavailable as exc:
            log.info("Matching postponed: %s", exc)
        except LLMError as exc:
            self.health.error("claude", str(exc))
        except Exception as exc:
            log.exception("Matching failed")
            self.health.error("matching", type(exc).__name__)
        return 0

    async def cycle(self) -> PollResult:
        """One scheduled check: collect, extract, match."""
        result = PollResult(stopped=True)
        try:
            result = await self.poll()
        except Exception as exc:
            log.exception("Polling failed")
            self.health.error("collector", type(exc).__name__)
        await self.update_rates()  # before extraction, so that new prices are checked with a rate
        await self.extract()
        await self.update_rates()
        await self.match()
        await self.collect_images()
        return result

    async def collect_images(self) -> int:
        try:
            return await self.fetch_images()
        except Exception as exc:
            log.exception("Photo collection failed")
            self.health.error("images", type(exc).__name__)
            return 0

    # --- reports and delivery ---------------------------------------------------------------

    async def report(self, kind: str, *, scheduled: bool = False) -> Report:
        return await self.reporter.create(kind, scheduled=scheduled)

    def charts(self, report: Report) -> list[tuple[str, bytes]]:
        try:
            with self.db.session() as session:
                return report_charts(session, self.settings, report.kind, report.period_start, report.period_end)
        except Exception as exc:
            log.exception("Charts failed")
            self.health.error("charts", type(exc).__name__)
            return []

    async def deliver(
        self, send: Callable[[str], Awaitable[None]], send_photo: Callable[[bytes, str], Awaitable[None]]
    ) -> None:
        """Send pending alerts and scheduled reports. Safe to call every minute."""
        async with self._deliver_lock:
            await deliver_alerts(self.db, self.settings, send, self.clock())
            with self.db.session() as session:
                reports = session.scalars(select(Report).where(
                    Report.scheduled.is_(True), Report.sent_at.is_(None)).order_by(Report.id)).all()
            for report in reports:
                await self.send_report(report, send, send_photo)

    async def send_report(
        self, report: Report, send: Callable[[str], Awaitable[None]],
        send_photo: Callable[[bytes, str], Awaitable[None]],
    ) -> None:
        # Claimed first: a crash never sends the same report twice.
        self._mark_sent(report.id, self.clock())
        parts = split_message(report.text)
        for index, part in enumerate(parts):
            try:
                await send(part)
            except Exception as exc:
                log.error("Report delivery failed: %s", type(exc).__name__)
                if index == 0:
                    self._mark_sent(report.id, None)
                return
        for caption, image in self.charts(report):
            try:
                await send_photo(image, caption)
            except Exception as exc:
                log.error("Chart delivery failed: %s", type(exc).__name__)

    def _mark_sent(self, report_id: int, when: Optional[datetime]) -> None:
        with self.db.session() as session:
            session.get(Report, report_id).sent_at = when
