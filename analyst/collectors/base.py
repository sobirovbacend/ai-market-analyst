"""The interface every platform collector implements."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

from ..db import Source


class CollectorError(Exception):
    """This source cannot be read now; other sources are not affected."""


class SourceRejected(CollectorError):
    """Not an acceptable public source. ``str(exc)`` is Uzbek text for the owner."""


class SessionInvalid(CollectorError):
    """The account session is missing or revoked; all collecting must stop."""


class RateLimited(CollectorError):
    """The platform asked for a long pause; stop collecting for today."""

    def __init__(self, seconds: int) -> None:
        super().__init__(f"platform asked to wait {seconds} seconds")
        self.seconds = seconds


@dataclass(frozen=True)
class SourceInfo:
    platform: str
    handle: str
    external_id: str
    access_key: str
    title: str


@dataclass(frozen=True)
class RawPost:
    external_id: int
    last_id: int  # highest platform id covered by this post (albums cover several)
    url: str
    published_at: datetime
    text: str
    media: str = "text"
    views: Optional[int] = None
    forwards: Optional[int] = None
    reactions: Optional[int] = None
    edited_at: Optional[datetime] = None
    photos: tuple[int, ...] = ()  # platform ids of the messages that carry a photo


class Collector(ABC):
    platform: str

    @abstractmethod
    async def resolve(self, handle: str) -> SourceInfo:
        """Check a user-supplied link and return the source's identity."""

    @abstractmethod
    async def refresh(self, source: Source) -> SourceInfo:
        """Current name and title of a known source; raises if it is gone."""

    @abstractmethod
    async def fetch_new(self, source: Source) -> list[RawPost]:
        """Posts newer than ``source.last_seen_id``, oldest first."""

    @abstractmethod
    async def fetch_since(self, source: Source, since: datetime) -> list[RawPost]:
        """All posts published after ``since`` (history and view refresh), oldest first."""

    async def fetch_photos(self, source: Source, ids: list[int]) -> dict[int, bytes]:
        """Photo files of one post by platform id; deleted ones are left out."""
        return {}

    async def close(self) -> None:
        return None
