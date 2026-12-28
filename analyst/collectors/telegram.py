"""Read-only collector for public Telegram channels (Telethon, the owner's account).

``ReadOnlyTelegram`` is the only place that touches Telethon. It can look up a
channel and read its posts, nothing else: no dialogs, contacts, private chats,
joining, sending, reacting, deleting or read acknowledgements.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, TypeVar

from telethon import TelegramClient, errors, functions, types

from ..db import Source
from .base import Collector, CollectorError, RateLimited, RawPost, SessionInvalid, SourceInfo, SourceRejected

log = logging.getLogger(__name__)
T = TypeVar("T")

MAX_WAIT_SECONDS = 3600
MAX_POSTS = 3000

_USERNAME = r"[A-Za-z][A-Za-z0-9_]{3,31}"
_LINK_RE = re.compile(rf"(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:s/)?({_USERNAME})(?:/\d+)?/?(?:\?.*)?", re.I)
_RESERVED = {"me", "self", "joinchat", "addlist", "share", "proxy", "socks", "addstickers", "login"}

SESSION_ERRORS = (
    errors.AuthKeyUnregisteredError, errors.AuthKeyDuplicatedError, errors.AuthKeyInvalidError,
    errors.SessionRevokedError, errors.SessionExpiredError, errors.UserDeactivatedError,
    errors.UserDeactivatedBanError, errors.UnauthorizedError,
)


def parse_handle(link: str) -> str:
    """'https://t.me/name/12', 't.me/name' or '@name' -> 'name'."""
    link = link.strip()
    match = _LINK_RE.fullmatch(link) or re.fullmatch(rf"@?({_USERNAME})", link)
    if not match or match[1].lower() in _RESERVED:
        raise SourceRejected(
            "Havola noto'g'ri. Faqat ochiq kanal havolasi qabul qilinadi, masalan: https://t.me/kanal_nomi"
        )
    return match[1]


class ReadOnlyTelegram:
    """The only allowed operations on the owner's account."""

    def __init__(self, session_path: Path, api_id: int, api_hash: str) -> None:
        self._session_path = Path(session_path)
        self._api = (api_id, api_hash)
        self._client: Optional[TelegramClient] = None

    async def connect(self) -> None:
        if self._client is None:
            if not self._session_path.exists():
                raise SessionInvalid("no Telethon session file")
            # receive_updates=False: private messages are never delivered to this process.
            self._client = TelegramClient(
                str(self._session_path), *self._api, receive_updates=False, flood_sleep_threshold=0
            )
        if not self._client.is_connected():
            await self._client.connect()
        if not await self._client.is_user_authorized():
            raise SessionInvalid("the Telethon session is not authorised")

    async def disconnect(self) -> None:
        if self._client is not None:
            await self._client.disconnect()
            self._client = None

    async def find_public(self, username: str) -> Any:
        """Look up one public username (a user, bot, group or channel object)."""
        await self.connect()
        result = await self._client(functions.contacts.ResolveUsernameRequest(username))
        if isinstance(result.peer, types.PeerChannel):
            return next((c for c in result.chats if c.id == result.peer.channel_id), None)
        return None

    async def get_channel(self, channel_id: int, access_hash: int) -> Any:
        await self.connect()
        result = await self._client(
            functions.channels.GetChannelsRequest([types.InputChannel(channel_id, access_hash)])
        )
        return result.chats[0] if result.chats else None

    async def read_posts(
        self, channel_id: int, access_hash: int, *, min_id: int = 0, since: Optional[datetime] = None
    ) -> list[Any]:
        """Channel messages, oldest first."""
        await self.connect()
        peer = types.InputPeerChannel(channel_id, access_hash)
        messages = []
        async for message in self._client.iter_messages(
            peer, limit=MAX_POSTS, min_id=min_id, offset_date=since, reverse=True
        ):
            messages.append(message)
        return messages

    async def read_photos(self, channel_id: int, access_hash: int, ids: list[int]) -> dict[int, bytes]:
        """Photos (never documents or videos) of the given channel messages."""
        await self.connect()
        peer = types.InputPeerChannel(channel_id, access_hash)
        photos = {}
        for message in await self._client.get_messages(peer, ids=ids):
            if message is not None and isinstance(message.media, types.MessageMediaPhoto):
                content = await self._client.download_media(message, file=bytes)
                if content:
                    photos[message.id] = content
        return photos


def _media_kind(message: Any) -> str:
    if getattr(message, "video", None):
        return "video"
    if getattr(message, "photo", None):
        return "photo"
    return "other" if getattr(message, "media", None) and not getattr(message, "web_preview", None) else "text"


def _reactions(message: Any) -> Optional[int]:
    reactions = getattr(message, "reactions", None)
    return sum(item.count for item in reactions.results) if reactions else None


def _largest(values: list[Optional[int]]) -> Optional[int]:
    known = [value for value in values if value is not None]
    return max(known) if known else None


def to_posts(messages: list[Any], handle: str) -> list[RawPost]:
    """Merge albums into single posts; skip service messages."""
    groups: dict[Any, list[Any]] = {}
    for message in messages:
        if message is None or getattr(message, "action", None) is not None:
            continue
        grouped = getattr(message, "grouped_id", None)
        groups.setdefault(("album", grouped) if grouped else message.id, []).append(message)
    posts = []
    for items in groups.values():
        items.sort(key=lambda m: m.id)
        first = items[0]
        kinds = [_media_kind(m) for m in items]
        media = next((k for k in ("video", "photo", "other") if k in kinds), "text")
        edits = [m.edit_date for m in items if getattr(m, "edit_date", None)]
        posts.append(RawPost(
            external_id=first.id,
            last_id=items[-1].id,
            url=f"https://t.me/{handle}/{first.id}",
            published_at=first.date,
            text="\n".join(t for t in ((m.message or "").strip() for m in items) if t),
            media=media,
            views=_largest([getattr(m, "views", None) for m in items]),
            forwards=_largest([getattr(m, "forwards", None) for m in items]),
            reactions=_largest([_reactions(m) for m in items]),
            edited_at=max(edits) if edits else None,
            photos=tuple(m.id for m in items if _media_kind(m) == "photo"),
        ))
    return sorted(posts, key=lambda p: p.external_id)


class TelegramCollector(Collector):
    platform = "telegram"

    def __init__(self, api: Any, *, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
        self.api = api
        self._sleep = sleep

    async def _call(self, action: Callable[[], Awaitable[T]]) -> T:
        """Run one read, waiting out short flood limits and translating errors."""
        waited = 0
        while True:
            try:
                return await action()
            except errors.FloodWaitError as exc:
                waited += exc.seconds + 1
                if waited > MAX_WAIT_SECONDS:
                    raise RateLimited(exc.seconds) from None
                log.warning("Telegram asked to wait %d seconds", exc.seconds)
                await self._sleep(exc.seconds + 1)
            except SESSION_ERRORS as exc:
                raise SessionInvalid(type(exc).__name__) from None
            except (errors.ChannelPrivateError, errors.ChannelInvalidError) as exc:
                raise CollectorError(f"channel is closed or unavailable ({type(exc).__name__})") from None
            except (errors.UsernameNotOccupiedError, errors.UsernameInvalidError):
                raise SourceRejected("Bunday kanal topilmadi.") from None
            except errors.RPCError as exc:
                raise CollectorError(f"Telegram error: {type(exc).__name__}") from None
            except (OSError, asyncio.TimeoutError) as exc:
                raise CollectorError(f"network error: {type(exc).__name__}") from None

    @staticmethod
    def _info(entity: Any) -> SourceInfo:
        """Accept only a public broadcast channel."""
        username = getattr(entity, "username", None)
        if not username:
            active = [u.username for u in (getattr(entity, "usernames", None) or []) if u.active]
            username = active[0] if active else None
        if not isinstance(entity, types.Channel) or not entity.broadcast or entity.megagroup:
            raise SourceRejected("Bu ochiq kanal emas (odam, bot yoki guruh). Faqat ochiq kanallar qabul qilinadi.")
        if not username:
            raise SourceRejected("Bu yopiq kanal. Faqat ochiq kanallar qabul qilinadi.")
        return SourceInfo("telegram", username, str(entity.id), str(entity.access_hash or 0), entity.title or username)

    async def resolve(self, handle: str) -> SourceInfo:
        username = parse_handle(handle)
        return self._info(await self._call(lambda: self.api.find_public(username)))

    async def refresh(self, source: Source) -> SourceInfo:
        ids = int(source.external_id), int(source.access_key or 0)
        entity = await self._call(lambda: self.api.get_channel(*ids))
        try:
            return self._info(entity)
        except SourceRejected:
            raise CollectorError("the channel is no longer public") from None

    async def _read(self, source: Source, **where: Any) -> list[RawPost]:
        ids = int(source.external_id), int(source.access_key or 0)
        return to_posts(await self._call(lambda: self.api.read_posts(*ids, **where)), source.handle)

    async def fetch_new(self, source: Source) -> list[RawPost]:
        return await self._read(source, min_id=source.last_seen_id)

    async def fetch_since(self, source: Source, since: datetime) -> list[RawPost]:
        return await self._read(source, since=since)

    async def fetch_photos(self, source: Source, ids: list[int]) -> dict[int, bytes]:
        channel = int(source.external_id), int(source.access_key or 0)
        return await self._call(lambda: self.api.read_photos(*channel, ids))

    async def close(self) -> None:
        await self.api.disconnect()


def login(session_path: Path, api_id: int, api_hash: str) -> str:
    """Interactive sign-in, run by a human in a terminal. Returns the account name."""
    from getpass import getpass

    session_path.parent.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(session_path), api_id, api_hash, receive_updates=False)
    client.start(
        phone=lambda: input("Telefon raqamingiz (+998...): "),
        code_callback=lambda: input("Telegram yuborgan kod: "),
        password=lambda: getpass("2FA parol (yozganda ko'rinmaydi): "),
    )
    try:
        me = client.loop.run_until_complete(client.get_me())
        return me.first_name or str(me.id)
    finally:
        client.disconnect()
