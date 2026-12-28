from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage, SendPhoto
from aiogram.types import Chat, Message, Update
from sqlalchemy import select

from analyst.bot import CLOSED_TEXT, Sender, build_dispatcher, make_bot
from analyst.db import ProductMatch, Source

from .conftest import BOT_TOKEN, NOW, OWNER, channel, msg

A55 = "Samsung Galaxy A55"


class Recorder(BaseSession):
    def __init__(self) -> None:
        super().__init__()
        self.requests: list[Any] = []

    async def make_request(self, bot, method, timeout=None):
        self.requests.append(method)
        if isinstance(method, (SendMessage, SendPhoto)):
            return Message(message_id=1, date=datetime.now(), chat=Chat(id=1, type="private"), text="x")
        return True

    async def stream_content(self, *args, **kwargs):
        yield b"name,category,price\nGalaxy A55,smartfon,1390000\n"

    async def close(self) -> None:
        return None


class Chatter:
    def __init__(self, world) -> None:
        self.world = world
        self.session = Recorder()
        self.bot = make_bot(BOT_TOKEN, session=self.session)
        self.dispatcher = build_dispatcher(world.service, Sender(self.bot, OWNER))
        self.count = 0

    async def _feed(self, payload: dict[str, Any]) -> list[Any]:
        before = len(self.session.requests)
        self.count += 1
        await self.dispatcher.feed_update(self.bot, Update.model_validate({"update_id": self.count, **payload}))
        for _ in range(200):  # let background commands finish
            pending = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
            if not pending:
                break
            await asyncio.wait(pending, timeout=5)
        return self.session.requests[before:]

    async def say(self, text: str, user: int = OWNER, **extra: Any) -> str:
        chat = extra.pop("chat", {"id": user, "type": "private"})
        body = {"message_id": self.count + 1, "date": 1_700_000_000, "chat": chat,
                "from": {"id": user, "is_bot": False, "first_name": "U"}} | ({"text": text} if text else {}) | extra
        sent = await self._feed({"message": body})
        return "\n".join(r.text for r in sent if isinstance(r, SendMessage))

    async def press(self, data: str, user: int = OWNER) -> list[Any]:
        person = {"id": user, "is_bot": False, "first_name": "U"}
        return await self._feed({"callback_query": {
            "id": "1", "from": person, "chat_instance": "1", "data": data,
            "message": {"message_id": 5, "date": 1_700_000_000, "chat": {"id": user, "type": "private"}, "text": "savol"}}})


@pytest.fixture
def chat(world):
    return Chatter(world)


def fill(world) -> int:
    source = world.source()
    world.post(source, 1, when=NOW - timedelta(days=1), offers=[{"name": A55, "price": 1_290_000}])
    world.own_product("Bizning A55", 1_390_000, matched=A55)
    return source


@pytest.mark.parametrize("text", ["/start", "/status", "/channels", "/price a55", "/report daily", "salom"])
async def test_strangers_see_nothing(world, chat, text):
    fill(world)
    assert await chat.say(text, user=999) == CLOSED_TEXT
    assert world.llm.calls == []


async def test_strangers_cannot_press_buttons_and_groups_are_ignored(world, chat):
    source = fill(world)
    sent = await chat.press(f"off:{source}", user=999)
    assert [type(r) for r in sent] == [AnswerCallbackQuery] and sent[0].text == CLOSED_TEXT
    with world.db.session() as session:
        assert session.get(Source, source).active is True
    assert await chat.say("/status", chat={"id": -5, "type": "group", "title": "g"}) == ""


async def test_add_flow(world, chat):
    world.telegram.add(channel(), [msg(1, "Samsung A55 1 200 000 so'm", date=NOW - timedelta(hours=3))])
    assert "Yozilishi" in await chat.say("/add https://t.me/shop_x")
    text = await chat.say("/add https://t.me/shop_x Raqobatchi <X>")
    assert "@shop_x qo'shildi" in text and "Tayyor: 1 ta post" in text
    assert "Raqobatchi &lt;X&gt;" in await chat.say("/channels")
    assert "❌" in await chat.say("/add https://t.me/+secret Yopiq")


async def test_price_compare_status(world, chat):
    fill(world)
    price = await chat.say("/price samsung a55")
    assert "Bizda: 1 390 000 so'm" in price and "https://t.me/shop_x/1" in price and "−7.2%" in price
    assert "topilmadi" in await chat.say("/price noutbuk")
    compare = await chat.say("/compare")
    assert "Biz qimmatmiz" in compare and "+7.8%" in compare
    status = await chat.say("/status")
    assert "Kanallar: 1 ta" in status and "Navbatdagi postlar: 0 ta" in status


async def test_match_buttons(world, chat):
    world.own_product("Bizning A55", 1_390_000, matched=A55, confirmed=False)
    world.post(world.source(), 1, offers=[{"name": A55, "price": 1_000_000}])
    assert "bir xil mahsulotmi" in await chat.say("/matches")
    sent = await chat.press("match:1:yes")
    assert any(isinstance(r, EditMessageText) and "Tasdiqlandi" in r.text for r in sent)
    with world.db.session() as session:
        assert session.scalar(select(ProductMatch.confirmed)) is True
    assert "arzon" in (await world.deliver())[0]


async def test_channel_off_alerts_toggle_report_and_help(world, chat):
    source = fill(world)
    assert "Kunlik hisobot" in await chat.say("/report daily")
    assert "Qaysi hisobot" in await chat.say("/report")
    sent = await chat.press("report:weekly")
    assert any(isinstance(r, SendPhoto) for r in sent)
    await chat.press("alerts:off")
    assert "o'chirilgan" in await chat.say("/alerts")
    await chat.press(f"off:{source}")
    assert "Hali kanal yo'q" in await chat.say("/channels")
    assert "/add" in await chat.say("/help")


async def test_upload_products(world, chat, monkeypatch):
    async def download(self, file, destination, **kwargs):
        destination.write(b"name,category,price\nGalaxy A55,smartfon,1390000\n")

    monkeypatch.setattr("aiogram.Bot.download", download)
    document = {"file_id": "f", "file_unique_id": "u", "file_name": "a.csv", "file_size": 40}
    assert "1 ta yangi" in await chat.say("", document=document)
    assert "Galaxy A55 — 1 390 000 so'm" in await chat.say("/products")
    assert "Faqat .xlsx" in await chat.say("", document=document | {"file_name": "a.exe"})
