"""Photo files: checking, re-encoding, storage and finding the same picture again.

Every picture, uploaded or collected, is decoded and written again as JPEG: hidden data
(EXIF, location) and anything that is not an image is lost. File names are hashes, never
names given by a person or a channel.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import warnings
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import Settings
from .db import OwnProductImage, Post, PostImage

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 50_000_000
MIN_SIDE = 64
GOOD_SIDE = 500  # smaller pictures are accepted with a warning
FULL_SIDE, SMALL_SIDE = 1600, 320
FORMATS = ("JPEG", "PNG", "WEBP")
# Bits of 64 that may differ for the same picture saved again. Deliberately strict:
# a missed copy costs a little work, a false one would mix up two products.
SAME_PICTURE_BITS = 4
FLAT = 8.0  # an almost one-coloured picture has no meaningful fingerprint
_NAME_RE = re.compile(r"[0-9a-f]{64}")


class ImageRejected(ValueError):
    """``str(exc)`` is Uzbek text for the owner."""


@dataclass(frozen=True)
class Picture:
    file: str
    full: bytes
    small: bytes
    phash: str  # "" when the picture is too plain
    width: int
    height: int


def _dct_matrix(size: int) -> np.ndarray:
    k, n = np.mgrid[0:size, 0:size]
    return np.cos(np.pi * k * (2 * n + 1) / (2 * size))


_DCT = _dct_matrix(32)


def fingerprint(image: Image.Image) -> str:
    """Perceptual hash (pHash): survives resizing and recompression, not another angle."""
    gray = np.asarray(image.convert("L").resize((32, 32), Image.Resampling.LANCZOS), dtype=np.float64)
    if gray.std() < FLAT:
        return ""
    low = (_DCT @ gray @ _DCT.T)[:8, :8].flatten()
    bits = low > np.median(low[1:])
    return f"{int(''.join('1' if bit else '0' for bit in bits), 2):016x}"


def distance(a: str, b: str) -> int:
    return (int(a, 16) ^ int(b, 16)).bit_count()


def _jpeg(image: Image.Image, side: int, quality: int) -> bytes:
    image = image.copy()
    image.thumbnail((side, side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=quality, optimize=True)
    return buffer.getvalue()


def read_picture(content: bytes) -> Picture:
    if len(content) > MAX_BYTES:
        raise ImageRejected("Rasm juda katta (10 MB gacha bo'lsin).")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # the size is checked below, before decoding
            with Image.open(io.BytesIO(content), formats=FORMATS) as opened:
                width, height = opened.size
                if width * height > MAX_PIXELS:
                    raise ImageRejected("Rasm o'lchami juda katta.")
                if min(width, height) < MIN_SIDE:
                    raise ImageRejected("Rasm juda kichik.")
                turned = ImageOps.exif_transpose(opened)
                if "A" in turned.getbands() or "transparency" in turned.info:
                    layer = turned.convert("RGBA")
                    image = Image.new("RGB", layer.size, "white")
                    image.paste(layer, mask=layer.getchannel("A"))
                else:
                    image = turned.convert("RGB")
    except (ImageRejected, MemoryError):
        raise
    except Exception:  # Pillow raises many types for broken files
        raise ImageRejected("Bu rasm emas yoki buzilgan. JPEG, PNG yoki WebP yuklang.") from None
    clean = Image.new("RGB", image.size)  # carries no metadata of the original
    clean.paste(image)
    full = _jpeg(clean, FULL_SIDE, 88)
    return Picture(hashlib.sha256(full).hexdigest(), full, _jpeg(clean, SMALL_SIDE, 80), fingerprint(clean), *clean.size)


class ImageStore:
    def __init__(self, settings: Settings) -> None:
        self.folder = settings.data_dir / "images"

    def path(self, file: str, small: bool = False) -> Path:
        if not _NAME_RE.fullmatch(file):
            raise ValueError("not an image name")
        return self.folder / file[:2] / f"{file}{'-small' if small else ''}.jpg"

    def save(self, picture: Picture) -> None:
        for small, content in ((False, picture.full), (True, picture.small)):
            target = self.path(picture.file, small)
            if target.exists():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_suffix(".part")
            partial.write_bytes(content)
            os.replace(partial, target)

    def delete_unused(self, session: Session, file: str) -> None:
        """Remove the files when no row needs them any more."""
        session.flush()
        used = session.scalar(select(OwnProductImage.id).where(OwnProductImage.file == file).limit(1)) or session.scalar(
            select(PostImage.id).where(PostImage.file == file, PostImage.status == "ready").limit(1))
        if not used:
            for small in (False, True):
                self.path(file, small).unlink(missing_ok=True)


def find_same(session: Session, image: PostImage, phash: str) -> Optional[int]:
    """The first post photo with the same picture. Its fingerprint stays after the file is deleted."""
    if not phash:
        return None
    rows = session.execute(select(PostImage.id, PostImage.phash).where(
        PostImage.phash != "", PostImage.duplicate_of.is_(None), PostImage.id != image.id).order_by(PostImage.id))
    return next((row.id for row in rows if distance(row.phash, phash) <= SAME_PICTURE_BITS), None)


def expire(session: Session, store: ImageStore, settings: Settings, now: datetime) -> int:
    """Delete old photo files of posts. The link, fingerprint and results stay."""
    old = session.scalars(select(PostImage).join(Post).where(
        PostImage.status == "ready", Post.published_at < now - timedelta(days=settings.image_keep_days))).all()
    for image in old:
        image.status = "expired"
    for file in {image.file for image in old}:
        store.delete_unused(session, file)
    return len(old)


def post_photos(session: Session, post_ids: set[int]) -> dict[int, list[int]]:
    """Post -> ids of its stored photos, in album order."""
    result: dict[int, list[int]] = {}
    for image_id, post_id in session.execute(
            select(PostImage.id, PostImage.post_id).where(PostImage.post_id.in_(post_ids), PostImage.status == "ready")
            .order_by(PostImage.external_id)):
        result.setdefault(post_id, []).append(image_id)
    return result


def own_photos(session: Session, product_ids: set[int]) -> dict[int, list[OwnProductImage]]:
    result: dict[int, list[OwnProductImage]] = {}
    for image in session.scalars(select(OwnProductImage).where(OwnProductImage.own_product_id.in_(product_ids))
                                 .order_by(OwnProductImage.id)):
        result.setdefault(image.own_product_id, []).append(image)
    return result
