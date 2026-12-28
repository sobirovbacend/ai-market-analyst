from __future__ import annotations

import inspect
import re
from datetime import timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from telethon import errors, functions, types

from analyst.collectors import telegram as module
from analyst.collectors.base import SourceRejected
from analyst.collectors.telegram import ReadOnlyTelegram, parse_handle, to_posts
from analyst.db import Alert, ErrorEvent, Offer, Post, Source
from analyst.service import AddError

from .conftest import NOW, channel, msg, offer_reply, raw_offer


def flood(seconds: int) -> errors.FloodWaitError:
    return errors.FloodWaitError(request=None, capture=seconds)


def posts(world) -> list[Post]:
    with world.db.session() as session:
        return list(session.scalars(select(Post).order_by(Post.external_id)))


@pytest.mark.parametrize("link, handle", [
    ("https://t.me/shop_x", "shop_x"), ("t.me/shop_x/123", "shop_x"), ("@shop_x", "shop_x"),
    ("https://t.me/s/shop_x?before=5", "shop_x"),
])
def test_links(link, handle):
    assert parse_handle(link) == handle


@pytest.mark.parametrize("link", ["https://t.me/+AbCdEf123", "https://t.me/joinchat/AAAA", "+998901234567", "self", "https://evil.com/shop"])
def test_bad_links(link):
    with pytest.raises(SourceRejected):
        parse_handle(link)


@pytest.mark.parametrize("entity", [
    None,  # what ReadOnlyTelegram returns for a user or a bot
    types.User(id=5, username="shop_x"),
    channel(username=None),
    channel(broadcast=False, megagroup=True),
])
async def test_only_public_channels_are_accepted(world, entity):
    world.telegram.entities["shop_x"] = entity
    with pytest.raises(AddError):
        await world.service.add_channel("@shop_x", "X")
    with world.db.session() as session:
        assert session.scalars(select(Source)).all() == []


async def test_read_only_wrapper_uses_only_read_requests(tmp_path):
    sent = []

    class Client:
        def is_connected(self):
            return True

        async def is_user_authorized(self):
            return True

        async def __call__(self, request):
            sent.append(type(request))
            peer = types.PeerUser(5)
            return SimpleNamespace(peer=peer, chats=[], users=[types.User(id=5)])

    api = ReadOnlyTelegram(tmp_path / "x.session", 1, "h")
    api._client = Client()
    assert await api.find_public("someone") is None  # a person is never returned
    await api.get_channel(1, 2)
    assert sent == [functions.contacts.ResolveUsernameRequest, functions.channels.GetChannelsRequest]


def test_no_write_or_private_calls_in_the_source():
    source = inspect.getsource(module)
    used = set(re.findall(r"functions\.(\w+\.\w+)", source))
    assert used == {"contacts.ResolveUsernameRequest", "channels.GetChannelsRequest"}
    client_calls = set(re.findall(r"_client\.(\w+)", source))
    assert client_calls == {"is_connected", "connect", "is_user_authorized", "disconnect", "iter_messages",
                            "get_messages", "download_media"}  # reading only
    for word in ("send_message", "JoinChannel", "send_read", "iter_dialogs", "get_dialogs", "SendReaction", "delete_"):
        assert word not in source


async def test_backfill_then_only_new_posts(world):
    old = msg(1, "eski", date=NOW - timedelta(days=40))
    world.telegram.add(channel(), [old, msg(2, "A55 1 200 000 so'm", date=NOW - timedelta(days=20)),
                                   msg(3, "A55 1 100 000 so'm", date=NOW - timedelta(days=2)), msg(4, "Salom")])
    source, added = await world.service.add_channel("https://t.me/shop_x", "Raqobatchi X")
    assert added == 3
    states = {p.external_id: (p.queued, p.extracted, p.backfill) for p in posts(world)}
    # 20 days old: history only; 2 days old: for Claude; a greeting: nothing to extract.
    assert states == {2: (False, False, True), 3: (True, False, True), 4: (False, True, True)}
    assert posts(world)[0].url == "https://t.me/shop_x/2"

    world.telegram.messages[1].append(msg(5, "yangi narx 5 000 so'm"))
    world.restart()
    result = await world.service.poll()
    assert result.new_posts == 1 and len(posts(world)) == 4
    assert (await world.service.poll()).new_posts == 0
    assert world.telegram.reads[-2]["min_id"] == 5
    assert world.telegram.resolved == ["shop_x"]  # the name was looked up only once


async def test_edit_keeps_old_price_and_adds_new(world):
    message = msg(1, "Samsung A55 1 200 000 so'm", date=NOW - timedelta(hours=5), views=10)
    world.telegram.add(channel(), [message])
    await world.service.add_channel("@shop_x", "X")
    world.llm.replies = [offer_reply([raw_offer("Samsung A55", 1_200_000)]), offer_reply([raw_offer("Samsung A55", 1_000_000)])]
    await world.service.extract()
    message.message, message.edit_date, message.views = "Samsung A55 1 000 000 so'm", NOW - timedelta(hours=1), 500
    await world.service.cycle()
    with world.db.session() as session:
        assert [o.price for o in session.scalars(select(Offer).order_by(Offer.id))] == [1_200_000, 1_000_000]
        assert session.scalar(select(Alert.payload).where(Alert.kind == "price_change"))["new"] == 1_000_000
    assert posts(world)[0].views == 500


def test_album_is_one_post():
    items = [msg(10, "", grouped_id=7, photo=object(), views=5), msg(11, "Matn", grouped_id=7, photo=object(), views=9),
             msg(12, "Boshqa"), msg(13, action=object())]
    result = to_posts(items, "shop")
    assert [(p.external_id, p.last_id, p.text, p.media) for p in result] == [(10, 11, "Matn", "photo"), (12, 12, "Boshqa", "text")]
    assert result[0].views == 9


async def test_short_flood_wait_is_waited_out(world):
    world.telegram.add(channel(), [msg(1, "x")])
    await world.service.add_channel("@shop_x", "X")
    world.telegram.failures[1] = [flood(30)]
    result = await world.service.poll()
    assert 31 in world.sleeps and result.channels == 1 and not result.errors


async def test_long_flood_wait_stops_collecting_for_the_day(world):
    for cid, name in ((1, "shop_a"), (2, "shop_b")):
        world.telegram.add(channel(cid, name), [msg(1, "x")])
        await world.service.add_channel(f"@{name}", name)
    world.telegram.failures[1] = [flood(4000)]
    result = await world.service.poll()
    assert result.stopped and result.channels == 0
    world.restart()
    reads = len(world.telegram.reads)
    assert (await world.service.poll()).stopped and len(world.telegram.reads) == reads
    assert "Telegram uzoq kutishni so'radi" in (await world.deliver())[0]
    world.clock.advance(days=1)
    assert (await world.service.poll()).channels == 2


async def test_one_broken_channel_does_not_stop_others(world):
    for cid, name in ((1, "shop_a"), (2, "shop_b"), (3, "shop_c")):
        world.telegram.add(channel(cid, name), [msg(1, "x")])
        await world.service.add_channel(f"@{name}", name)
    del world.telegram.entities["shop_a"]
    world.telegram.failures[1] = [errors.ChannelPrivateError(request=None)]
    world.telegram.failures[2] = [ValueError("boom")]
    world.sleeps.clear()
    result = await world.service.poll()
    assert result.channels == 1 and len(result.errors) == 2
    with world.db.session() as session:
        saved = {s.handle: s.last_error for s in session.scalars(select(Source))}
    assert saved["shop_a"] and saved["shop_b"] and saved["shop_c"] is None
    assert len(world.sleeps) == 2 and all(3 <= s <= 8 for s in world.sleeps)
    text = "\n".join(await world.deliver())
    assert "@shop_a" in text and "@shop_b" in text
    # The same error again within an hour: recorded, but no second message.
    world.telegram.failures[1] = [errors.ChannelPrivateError(request=None)]
    await world.service.poll()
    assert await world.deliver() == []
    with world.db.session() as session:
        assert len(session.scalars(select(ErrorEvent)).all()) == 3


async def test_revoked_session_tells_the_owner_to_log_in(world):
    world.telegram.add(channel(), [msg(1, "x")])
    await world.service.add_channel("@shop_x", "X")
    world.telegram.failures[1] = [errors.AuthKeyUnregisteredError(request=None)]
    assert (await world.service.poll()).stopped
    assert "python -m analyst login" in (await world.deliver())[0]


async def test_rename_is_followed(world):
    world.telegram.add(channel(), [msg(1, "x")])
    await world.service.add_channel("@shop_x", "X")
    world.telegram.entities = {"shop_new": channel(username="shop_new")}
    world.telegram.messages[1].append(msg(2, "y"))
    assert (await world.service.poll()).channels == 1
    assert posts(world)[-1].url == "https://t.me/shop_new/2"
    assert "shop_new" in (await world.deliver())[0]


async def test_channel_limit_and_own_channel(make_world):
    world = make_world(MAX_CHANNELS="1")
    world.telegram.add(channel(1, "ours_shop"), [msg(1, "x")])
    world.telegram.add(channel(2, "shop_b"), [msg(1, "x")])
    await world.service.add_channel("@ours_shop", "", own=True)
    with pytest.raises(AddError, match="chegarasiga"):
        await world.service.add_channel("@shop_b", "B")
