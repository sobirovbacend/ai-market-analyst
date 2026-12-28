"""Offline harness: fake Telethon API, fake Claude, recording Bot API session, fake clock."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any

import pytest
from telethon import types

from analyst.attributes import storage_of
from analyst.collectors.telegram import TelegramCollector
from analyst.config import load_settings
from analyst.db import Competitor, Database, Offer, OwnProduct, Post, ProductMatch, Source
from analyst.health import Health
from analyst.llm import LLMInvalidOutput
from analyst.normalize import content_hash, product_key
from analyst.service import Service

UTC = timezone.utc
OWNER = 111
BOT_TOKEN = "123456:TEST-token_for_tests_abcdefghijklmnop"
OAUTH = "sk-ant-oat01-" + "T" * 40
API_HASH = "0123456789abcdef0123456789abcdef"
NOW = datetime(2026, 3, 10, 9, 0, tzinfo=UTC)  # Tuesday 14:00 in Tashkent


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


def env_text(**overrides: str) -> str:
    values = {
        "TELEGRAM_API_ID": "12345", "TELEGRAM_API_HASH": API_HASH, "BOT_TOKEN": BOT_TOKEN,
        "OWNER_ID": str(OWNER), "CLAUDE_CODE_OAUTH_TOKEN": OAUTH, "CLAUDE_BIN": "claude-not-used",
    } | overrides
    return "\n".join(f"{key}={value}" for key, value in values.items())


def make_settings(tmp_path, **overrides: str):
    env = tmp_path / ".env"
    env.write_text(env_text(**overrides), encoding="utf-8")
    return load_settings(env)


def channel(cid: int = 1, username: str | None = "shop_x", title: str = "Shop X", **kwargs: Any) -> types.Channel:
    options = {"broadcast": True, "megagroup": False} | kwargs
    return types.Channel(id=cid, title=title, photo=types.ChatPhotoEmpty(), date=NOW, access_hash=cid * 1000,
                         username=username, **options)


def msg(mid: int, text: str = "", *, date: datetime = NOW, views: int | None = 100, **kwargs: Any) -> SimpleNamespace:
    values = {"action": None, "grouped_id": None, "edit_date": None, "forwards": 1, "reactions": None,
              "photo": None, "video": None, "media": None} | kwargs
    return SimpleNamespace(id=mid, message=text, date=date, views=views, **values)


class FakeTelegram:
    """Stands in for ReadOnlyTelegram. ``failures[channel_id]`` is raised once per queued item."""

    def __init__(self) -> None:
        self.entities: dict[str, Any] = {}
        self.messages: dict[int, list[Any]] = {}
        self.failures: dict[int, list[Exception]] = {}
        self.resolved: list[str] = []
        self.reads: list[dict[str, Any]] = []
        self.photos: dict[int, bytes] = {}
        self.photo_reads: list[list[int]] = []

    def add(self, entity: types.Channel, messages: list[Any] = ()) -> None:
        self.entities[entity.username] = entity
        self.messages[entity.id] = list(messages)

    def _fail(self, cid: int) -> None:
        if self.failures.get(cid):
            raise self.failures[cid].pop(0)

    async def find_public(self, username: str) -> Any:
        self.resolved.append(username)
        return self.entities.get(username)

    async def get_channel(self, channel_id: int, access_hash: int) -> Any:
        self._fail(channel_id)
        return next((e for e in self.entities.values() if e.id == channel_id), None)

    async def read_posts(self, channel_id, access_hash, *, min_id=0, since=None) -> list[Any]:
        self._fail(channel_id)
        self.reads.append({"channel": channel_id, "min_id": min_id, "since": since})
        return [m for m in self.messages[channel_id] if m.id > min_id and (since is None or m.date >= since)]

    async def read_photos(self, channel_id, access_hash, ids) -> dict[int, bytes]:
        self._fail(channel_id)
        self.photo_reads.append(list(ids))
        return {i: self.photos[i] for i in ids if i in self.photos}

    async def disconnect(self) -> None:
        return None


class FakeLLM:
    """Queued replies (values, exceptions or callables of the user text)."""

    def __init__(self) -> None:
        self.replies: list[Any] = []
        self.calls: list[SimpleNamespace] = []

    async def complete_json(self, system, user, model, *, purpose, validate):
        self.calls.append(SimpleNamespace(system=system, user=user, model=model, purpose=purpose))
        for _ in range(2):  # like ClaudeLLM: one more try after an invalid reply
            reply = self.replies.pop(0) if self.replies else self.default(user, purpose)
            if isinstance(reply, Exception):
                raise reply
            try:
                return validate(reply(user) if callable(reply) else reply)
            except ValueError:
                continue
        raise LLMInvalidOutput("invalid twice")

    @staticmethod
    def default(user: str, purpose: str) -> Any:
        if purpose == "extract":
            return {"posts": [{"id": p["id"], "offers": []} for p in json.loads(user)["posts"]]}
        if purpose == "matching":
            return {"pairs": [{"id": p["id"], "same": False, "confidence": 0.9} for p in json.loads(user)["pairs"]]}
        return {"insights": [], "recommendations": []}


def offer_reply(*per_post: list[dict[str, Any]]) -> dict[str, Any]:
    return {"posts": [{"id": i, "offers": offers} for i, offers in enumerate(per_post, 1)]}


def raw_offer(name: str, price: float | None = None, **kwargs: Any) -> dict[str, Any]:
    return {"name": name, "price": price, "currency": "UZS", "confidence": 0.95, "category": "smartfon"} | kwargs


class World:
    def __init__(self, tmp_path, **settings: str) -> None:
        self.settings = make_settings(tmp_path, **settings)
        self.clock = Clock()
        self.db = Database(self.settings.database_url)
        self.db.create_all()
        self.telegram = FakeTelegram()
        self.llm = FakeLLM()
        self.sleeps: list[float] = []
        self.sent: list[str] = []
        self.photos: list[bytes] = []
        self.restart()

    def restart(self) -> None:
        """A new process over the same database."""
        async def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)

        self.health = Health(self.db, self.settings, self.clock)
        self.service = Service(
            self.db, self.settings, TelegramCollector(self.telegram, sleep=sleep), self.llm, self.health,
            clock=self.clock, sleep=sleep)

    async def deliver(self) -> list[str]:
        """Messages delivered by this call."""
        before = len(self.sent)

        async def send(text: str) -> None:
            self.sent.append(text)

        async def photo(image: bytes, caption: str) -> None:
            self.photos.append(image)

        await self.service.deliver(send, photo)
        return self.sent[before:]

    # Direct database seeding for detector and report tests.
    def source(self, name: str = "Raqobatchi X", handle: str = "shop_x", own: bool = False, cid: int = 1) -> int:
        with self.db.session() as session:
            competitor = Competitor(name=name, is_own=own)
            session.add(competitor)
            session.flush()
            source = Source(competitor_id=competitor.id, handle=handle, external_id=str(cid), access_key="1",
                            title=name, last_seen_id=1, last_polled_at=self.clock())
            session.add(source)
            session.flush()
            return source.id

    def post(self, source_id: int, mid: int, *, when: datetime | None = None, views: int | None = 100,
             text: str = "post", offers: list[dict[str, Any]] = (), backfill: bool = False, media: str = "photo") -> int:
        when = when or self.clock()
        with self.db.session() as session:
            source = session.get(Source, source_id)
            post = Post(source_id=source_id, external_id=mid, url=f"https://t.me/{source.handle}/{mid}",
                        published_at=when, text=text, content_hash=content_hash(f"{source_id}/{mid}"), views=views,
                        extracted=True, backfill=backfill, media=media)
            session.add(post)
            session.flush()
            for item in offers:
                values = {"confidence": 0.95, "verified": True, "currency": "UZS", "category": "smartfon"} | item
                name = values.pop("name")
                values = {"storage": storage_of(name) or "128gb", "condition": "used"} | values
                session.add(Offer(post_id=post.id, competitor_id=source.competitor_id, content_hash=post.content_hash,
                                  observed_at=when, name_raw=name, product_key=product_key(name), **values))
            return post.id

    def own_product(self, name: str, price: float | None, matched: str | None = None, confirmed: bool = True,
                    **values: Any) -> int:
        values = {"storage": storage_of(name) or "128gb", "condition": "used", "category": "smartfon"} | values
        with self.db.session() as session:
            product = OwnProduct(name=name, product_key=product_key(name), price=price, **values)
            session.add(product)
            session.flush()
            if matched:
                session.add(ProductMatch(own_product_id=product.id, competitor_product_key=product_key(matched),
                                         method="manual", confidence=1.0, confirmed=confirmed))
            return product.id


@pytest.fixture
def world(tmp_path):
    item = World(tmp_path)
    yield item
    item.db.dispose()


@pytest.fixture
def make_world(tmp_path):
    made = []

    def factory(**settings: str) -> World:
        made.append(World(tmp_path, **settings))
        return made[-1]

    yield factory
    for item in made:
        item.db.dispose()


