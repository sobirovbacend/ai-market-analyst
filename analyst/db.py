"""Database models. All times are stored in UTC. History is never deleted."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from sqlalchemy import (
    JSON, BigInteger, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, create_engine, event,
)
from sqlalchemy.engine import make_url
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class UTCDateTime(TypeDecorator):
    """Aware datetimes in Python, naive UTC in the database (same on every engine)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: Optional[datetime], dialect: Any) -> Optional[datetime]:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime is not allowed")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value: Optional[datetime], dialect: Any) -> Optional[datetime]:
        return None if value is None else value.replace(tzinfo=timezone.utc)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: UTCDateTime, date: Date, dict: JSON, list: JSON}


class Competitor(Base):
    __tablename__ = "competitors"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    is_own: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Source(Base):
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("platform", "external_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    competitor_id: Mapped[int] = mapped_column(ForeignKey("competitors.id"), index=True)
    platform: Mapped[str] = mapped_column(String(30), default="telegram")
    handle: Mapped[str] = mapped_column(String(100))
    external_id: Mapped[str] = mapped_column(String(100))
    # Platform-specific access data (Telegram: access_hash), so names are not resolved again.
    access_key: Mapped[str] = mapped_column(String(100), default="")
    title: Mapped[str] = mapped_column(String(300), default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_id: Mapped[int] = mapped_column(BigInteger, default=0)
    last_polled_at: Mapped[Optional[datetime]]
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    competitor: Mapped[Competitor] = relationship()


class Post(Base):
    __tablename__ = "posts"
    __table_args__ = (
        UniqueConstraint("source_id", "external_id"),
        Index("ix_posts_queue", "queued", "published_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id"))
    external_id: Mapped[int] = mapped_column(BigInteger)
    url: Mapped[str] = mapped_column(String(300))
    published_at: Mapped[datetime] = mapped_column(index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    media: Mapped[str] = mapped_column(String(20), default="text")  # text / photo / video / other
    views: Mapped[Optional[int]] = mapped_column(Integer)
    forwards: Mapped[Optional[int]] = mapped_column(Integer)
    reactions: Mapped[Optional[int]] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64), index=True)
    edited_at: Mapped[Optional[datetime]]
    extracted: Mapped[bool] = mapped_column(Boolean, default=False)
    # Waiting for Claude. Old backfill posts are kept with extracted=False, queued=False.
    queued: Mapped[bool] = mapped_column(Boolean, default=False)
    extract_attempts: Mapped[int] = mapped_column(Integer, default=0)
    # Collected as history when the channel was added: a baseline, never an alert.
    backfill: Mapped[bool] = mapped_column(Boolean, default=False)
    source: Mapped[Source] = relationship()


class Offer(Base):
    __tablename__ = "offers"
    __table_args__ = (Index("ix_offers_history", "competitor_id", "product_key", "observed_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id"), index=True)
    competitor_id: Mapped[int] = mapped_column(ForeignKey("competitors.id"))
    # Which version of the post text this came from; edited posts add new rows.
    content_hash: Mapped[str] = mapped_column(String(64))
    # When this price was seen: publish time, or edit time for an edited post.
    observed_at: Mapped[datetime]
    name_raw: Mapped[str] = mapped_column(String(300))
    product_key: Mapped[str] = mapped_column(String(300))
    category: Mapped[str] = mapped_column(String(100), default="")
    price: Mapped[Optional[float]] = mapped_column(Float)
    price_from: Mapped[bool] = mapped_column(Boolean, default=False)  # "dan boshlab" / "от"
    old_price: Mapped[Optional[float]] = mapped_column(Float)
    currency: Mapped[Optional[str]] = mapped_column(String(3))
    discount_percent: Mapped[Optional[float]] = mapped_column(Float)
    is_promo: Mapped[bool] = mapped_column(Boolean, default=False)
    promo_text: Mapped[str] = mapped_column(Text, default="")
    in_stock: Mapped[Optional[bool]] = mapped_column(Boolean)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    verified: Mapped[bool] = mapped_column(Boolean, default=False)
    model: Mapped[str] = mapped_column(String(100), default="")
    extracted_at: Mapped[datetime] = mapped_column(default=utcnow)
    # Read from the post by rules (attributes.py); "" = not stated.
    storage: Mapped[str] = mapped_column(String(20), default="")
    condition: Mapped[str] = mapped_column(String(10), default="")  # new / used
    color: Mapped[str] = mapped_column(String(100), default="")
    # confirmed: may be used; review: waits for a person; rejected: kept only as history.
    data_status: Mapped[str] = mapped_column(String(10), default="confirmed", index=True)
    review_reason: Mapped[str] = mapped_column(String(300), default="")
    approved: Mapped[bool] = mapped_column(Boolean, default=False)  # a person said the price is right
    post: Mapped[Post] = relationship()
    competitor: Mapped[Competitor] = relationship()


class ExtractionCache(Base):
    """Raw extraction result per text, so the same text is never sent twice."""

    __tablename__ = "extraction_cache"
    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    offers: Mapped[list] = mapped_column(JSON)
    model: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class OwnProduct(Base):
    """One of our products. The same model may exist twice: new and used."""

    __tablename__ = "own_products"
    __table_args__ = (UniqueConstraint("product_key", "condition", name="uq_own_products_key_condition"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(300))
    product_key: Mapped[str] = mapped_column(String(300))
    category: Mapped[str] = mapped_column(String(100), default="")
    price: Mapped[Optional[float]] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3), default="UZS")
    url: Mapped[str] = mapped_column(String(500), default="")
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
    storage: Mapped[str] = mapped_column(String(20), default="")
    condition: Mapped[str] = mapped_column(String(10), default="")  # new / used
    color: Mapped[str] = mapped_column(String(100), default="")
    cost: Mapped[Optional[float]] = mapped_column(Float)  # purchase price, same currency
    archived: Mapped[bool] = mapped_column(Boolean, default=False)


class OwnProductImage(Base):
    __tablename__ = "own_product_images"
    __table_args__ = (UniqueConstraint("own_product_id", "file"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    own_product_id: Mapped[int] = mapped_column(ForeignKey("own_products.id"))
    angle: Mapped[str] = mapped_column(String(10), default="")  # front / back / side / other
    color: Mapped[str] = mapped_column(String(100), default="")
    file: Mapped[str] = mapped_column(String(64))  # SHA-256 of the stored picture, see images.py
    phash: Mapped[str] = mapped_column(String(16))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class PostImage(Base):
    """One photo of a post. The file is removed after a while, the row stays."""

    __tablename__ = "post_images"
    __table_args__ = (UniqueConstraint("post_id", "external_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("posts.id"))
    external_id: Mapped[int] = mapped_column(BigInteger)  # platform id of the message with this photo
    status: Mapped[str] = mapped_column(String(10), default="pending", index=True)  # ready / failed / expired
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    file: Mapped[str] = mapped_column(String(64), default="", index=True)
    phash: Mapped[str] = mapped_column(String(16), default="")
    width: Mapped[Optional[int]] = mapped_column(Integer)
    height: Mapped[Optional[int]] = mapped_column(Integer)
    # The first stored photo that shows the same picture; it need not be analysed again.
    duplicate_of: Mapped[Optional[int]] = mapped_column(ForeignKey("post_images.id"))
    post: Mapped[Post] = relationship()


class OwnPrice(Base):
    """Our own price history, needed for the price dynamics chart."""

    __tablename__ = "own_prices"
    id: Mapped[int] = mapped_column(primary_key=True)
    own_product_id: Mapped[int] = mapped_column(ForeignKey("own_products.id"), index=True)
    price: Mapped[float] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(3))
    since: Mapped[datetime]


class ProductMatch(Base):
    __tablename__ = "product_matches"
    __table_args__ = (UniqueConstraint("own_product_id", "competitor_product_key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    own_product_id: Mapped[int] = mapped_column(ForeignKey("own_products.id"))
    competitor_product_key: Mapped[str] = mapped_column(String(300), index=True)
    method: Mapped[str] = mapped_column(String(10))  # manual / fuzzy / ai
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    # Rejected pairs are remembered so they are not proposed again.
    rejected: Mapped[bool] = mapped_column(Boolean, default=False)
    asked_at: Mapped[Optional[datetime]]
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    decided_at: Mapped[Optional[datetime]]  # when a person confirmed or rejected it
    own_product: Mapped[OwnProduct] = relationship()


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(30))
    severity: Mapped[str] = mapped_column(String(10))  # info / important
    text: Mapped[str] = mapped_column(Text)
    dedupe_key: Mapped[str] = mapped_column(String(500), unique=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    suppressed: Mapped[bool] = mapped_column(Boolean, default=False)  # alerts were switched off
    retracted: Mapped[bool] = mapped_column(Boolean, default=False)  # found to be wrong later: never shown
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    sent_at: Mapped[Optional[datetime]] = mapped_column(index=True)


class Report(Base):
    __tablename__ = "reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    period_start: Mapped[datetime]
    period_end: Mapped[datetime]
    text: Mapped[str] = mapped_column(Text)
    scheduled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    sent_at: Mapped[Optional[datetime]]


class LlmUsage(Base):
    __tablename__ = "llm_usage"
    id: Mapped[int] = mapped_column(primary_key=True)
    purpose: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)


class RuntimeState(Base):
    __tablename__ = "runtime_state"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[str] = mapped_column(Text)


class ErrorEvent(Base):
    __tablename__ = "error_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    component: Mapped[str] = mapped_column(String(50))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(default=utcnow, index=True)
    notified: Mapped[bool] = mapped_column(Boolean, default=False)


class ExchangeRate(Base):
    """Official rate: so'm for one unit of the currency on ``day``."""

    __tablename__ = "exchange_rates"
    currency: Mapped[str] = mapped_column(String(3), primary_key=True)
    day: Mapped[date] = mapped_column(primary_key=True)
    rate: Mapped[float] = mapped_column(Float)
    rate_date: Mapped[date]  # publication date; earlier than ``day`` on days off
    source: Mapped[str] = mapped_column(String(50), default="cbu.uz")
    fetched_at: Mapped[datetime] = mapped_column(default=utcnow)


class PriceReview(Base):
    """A person's decision about one extracted price. The last one for an offer is in force."""

    __tablename__ = "price_reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"), index=True)
    username: Mapped[str] = mapped_column(String(50))
    decision: Mapped[str] = mapped_column(String(10))  # correct / wrong / fix / undo
    old_price: Mapped[Optional[float]] = mapped_column(Float)
    old_currency: Mapped[Optional[str]] = mapped_column(String(3))
    new_price: Mapped[Optional[float]] = mapped_column(Float)
    new_currency: Mapped[Optional[str]] = mapped_column(String(3))
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class AppUser(Base):
    """A person who can sign in to the website."""

    __tablename__ = "app_users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)  # lower case
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20), default="owner")  # owner / admin / viewer
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class WebSession(Base):
    """A signed-in browser. Only a hash of the cookie is stored."""

    __tablename__ = "web_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("app_users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(default=utcnow)
    user: Mapped[AppUser] = relationship()


class AuthEvent(Base):
    """Audit trail of the website; also the source for login throttling."""

    __tablename__ = "auth_events"
    __table_args__ = (Index("ix_auth_events_username_at", "username", "created_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # login_ok / login_failed / logout / password_set
    username: Mapped[str] = mapped_column(String(50))
    ip: Mapped[str] = mapped_column(String(45), default="")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class Database:
    def __init__(self, url: str) -> None:
        parsed = make_url(url)
        is_sqlite = parsed.get_backend_name() == "sqlite"
        if is_sqlite and parsed.database and parsed.database != ":memory:":
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(url)
        if is_sqlite:
            @event.listens_for(self.engine, "connect")
            def _pragmas(connection: Any, _record: Any) -> None:
                cursor = connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=10000")
                cursor.close()
        self._sessions = sessionmaker(self.engine, expire_on_commit=False)

    def create_all(self) -> None:
        """Create a new database or upgrade an existing one (after a backup)."""
        from .migrate import upgrade

        upgrade(self.engine)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """One transaction: commit on success, roll back on error."""
        with self._sessions() as session:
            try:
                yield session
                session.commit()
            except BaseException:
                session.rollback()
                raise

    def dispose(self) -> None:
        self.engine.dispose()


def get_state(session: Session, key: str) -> Optional[str]:
    row = session.get(RuntimeState, key)
    return row.value if row else None


def set_state(session: Session, key: str, value: Optional[str]) -> None:
    row = session.get(RuntimeState, key)
    if value is None:
        if row:
            session.delete(row)
    elif row:
        row.value = value
    else:
        session.add(RuntimeState(key=key, value=value))
    session.flush()


def get_time_state(session: Session, key: str) -> Optional[datetime]:
    raw = get_state(session, key)
    return datetime.fromisoformat(raw) if raw else None
