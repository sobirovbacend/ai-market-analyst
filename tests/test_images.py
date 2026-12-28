"""Photo files: safety, storage, duplicates, collecting from posts and the website."""

from __future__ import annotations

import io
from datetime import timedelta

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import select
from telethon import errors

from analyst.db import OwnProductImage, Post, PostImage, Source
from analyst.images import ImageRejected, ImageStore, distance, read_picture

from .conftest import NOW, channel, msg
from .test_web_market import open_site


def drawing(seed: int = 1, size: tuple[int, int] = (800, 600)) -> Image.Image:
    noise = np.random.default_rng(seed).integers(0, 255, (6, 8, 3), dtype=np.uint8)
    return Image.fromarray(noise).resize(size, Image.Resampling.BICUBIC)


def encoded(image: Image.Image, kind: str = "JPEG", **options) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, kind, **options)
    return buffer.getvalue()


# --- one file --------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["JPEG", "PNG", "WEBP"])
def test_pictures_are_written_again_without_metadata(kind):
    exif = Image.Exif()
    exif[0x010E], exif[0x0112] = "SECRET-PLACE", 6  # description and "turn by 90 degrees"
    picture = read_picture(encoded(drawing(), kind, exif=exif) + b"<script>SECRET-TAIL</script>")
    assert (picture.width, picture.height) == (600, 800)
    for content in (picture.full, picture.small):
        assert content.startswith(b"\xff\xd8") and b"SECRET" not in content
        assert not Image.open(io.BytesIO(content)).getexif()


@pytest.mark.parametrize("content, reason", [
    (b"", "rasm emas"), (b"<svg onload=alert(1)>", "rasm emas"), (b"MZ" + b"\0" * 500, "rasm emas"),
    (encoded(drawing())[:3000], "rasm emas"), (encoded(drawing(), "GIF"), "rasm emas"),
    (encoded(drawing(size=(40, 40))), "kichik"), (b"x" * (10 * 1024 * 1024 + 1), "katta"),
    (encoded(Image.new("1", (9000, 9000)), "PNG"), "katta")])
def test_unsafe_files_are_refused(content, reason):
    with pytest.raises(ImageRejected, match=reason):
        read_picture(content)


def test_large_pictures_are_reduced_and_transparency_becomes_white():
    picture = read_picture(encoded(drawing(size=(4000, 3000))))
    assert max(Image.open(io.BytesIO(picture.full)).size) == 1600 and max(Image.open(io.BytesIO(picture.small)).size) == 320
    clear = read_picture(encoded(Image.new("RGBA", (200, 200), (0, 0, 0, 0)), "PNG"))
    assert Image.open(io.BytesIO(clear.full)).getpixel((9, 9)) == (255, 255, 255)
    assert clear.phash == ""  # a plain picture has no fingerprint: it would equal every other plain one


def test_fingerprint_recognises_a_recompressed_copy_only():
    first = read_picture(encoded(drawing()))
    copy = read_picture(encoded(drawing().resize((500, 375)), quality=40))
    assert first.file != copy.file and distance(first.phash, copy.phash) <= 4
    assert all(distance(first.phash, read_picture(encoded(drawing(seed))).phash) > 12 for seed in range(2, 12))


@pytest.mark.parametrize("name", ["../../.env", "", "A" * 64, "a" * 63])
def test_file_names_cannot_leave_the_folder(world, name):
    with pytest.raises(ValueError):
        ImageStore(world.settings).path(name)


# --- photos of posts ---------------------------------------------------------------------------


async def follow(world, *messages) -> None:
    world.telegram.add(channel(), list(messages))
    await world.service.add_channel("@shop_x", "X")


def rows(world) -> list[PostImage]:
    with world.db.session() as session:
        return list(session.scalars(select(PostImage).order_by(PostImage.external_id)))


async def test_albums_are_downloaded_once(world):
    world.telegram.photos = {i: encoded(drawing(i)) for i in (1, 2, 3)}
    await follow(world, msg(1, "A", photo=1, grouped_id=7), msg(2, photo=1, grouped_id=7), msg(3, "B", photo=1),
                 msg(4, "video", video=1), msg(5, "eski", photo=1, date=NOW - timedelta(days=15)))
    assert [row.external_id for row in rows(world)] == [1, 2, 3]
    assert await world.service.fetch_images() == 3
    await world.service.cycle()
    assert sorted(world.telegram.photo_reads) == [[1, 2], [3]]
    store = ImageStore(world.settings)
    for row in rows(world):
        assert row.status == "ready" and store.path(row.file).is_file() and store.path(row.file, True).is_file()


async def test_a_copy_points_to_the_first_photo(world):
    world.telegram.photos = {1: encoded(drawing()), 2: encoded(drawing(), quality=50), 3: encoded(drawing(5))}
    await follow(world, *(msg(i, f"p{i}", photo=1, date=NOW - timedelta(hours=9 - i)) for i in (1, 2, 3)))
    await world.service.fetch_images()
    copies = [row for row in rows(world) if row.duplicate_of]
    assert len(copies) == 1 and {copies[0].external_id, *(r.external_id for r in rows(world) if r.id == copies[0].duplicate_of)} == {1, 2}


async def test_posts_collected_before_photos_existed_are_completed(world):
    world.telegram.photos = {1: encoded(drawing())}
    await follow(world, msg(1, "A", photo=1, date=NOW - timedelta(days=10)))
    with world.db.session() as session:
        session.delete(session.scalar(select(PostImage)))
    await world.service.cycle()
    assert [row.status for row in rows(world)] == ["ready"]


async def test_missing_and_broken_photos_do_not_stop_the_rest(world):
    world.telegram.photos = {2: b"junk", 3: encoded(drawing())}
    await follow(world, *(msg(i, f"p{i}", photo=1) for i in (1, 2, 3)))
    for _ in range(4):
        await world.service.fetch_images()
    assert [(row.status, row.attempts) for row in rows(world)] == [("failed", 3), ("failed", 1), ("ready", 1)]


async def test_a_long_flood_wait_stops_and_keeps_the_queue(world):
    await follow(world, msg(1, "A", photo=1), msg(2, "B", photo=1))
    world.telegram.failures[1] = [errors.FloodWaitError(None, 7200)]
    assert await world.service.fetch_images() == 0
    assert world.service.collecting_blocked_until() and [row.status for row in rows(world)] == ["pending", "pending"]


async def test_old_files_are_deleted_but_the_row_stays(world):
    world.telegram.photos = {1: encoded(drawing())}
    await follow(world, msg(1, "A", photo=1))
    await world.service.fetch_images()
    path = ImageStore(world.settings).path(rows(world)[0].file)
    world.clock.advance(days=89)
    await world.service.fetch_images()
    assert path.is_file()
    world.clock.advance(days=2)
    await world.service.fetch_images()
    assert not path.exists() and rows(world)[0].status == "expired" and rows(world)[0].phash


# --- website --------------------------------------------------------------------------------------


def test_product_photos_on_the_website(world):
    site = open_site(world)
    product, twin = world.own_product("iPhone 13 128GB", 400, color="qora"), world.own_product("iPhone 14 128GB", 500)
    content = encoded(drawing())
    url = f"/api/products/{product}/images"
    reply = site.post(url, params={"angle": "front"}, content=content)
    assert reply.status_code == 201 and reply.json()["color"] == "qora" and not reply.json()["small"]
    image = reply.json()["id"]
    assert site.post(url, content=content).status_code == 409
    assert site.post(url, content=b"<svg/>").status_code == 422
    assert site.post(url, content=b"x" * (10 * 1024 * 1024 + 1)).status_code == 413
    assert site.post(url, params={"angle": "top"}, content=content).status_code == 422
    assert site.post("/api/products/999/images", content=content).status_code == 404

    shown = site.get(f"/api/images/own/{image}", params={"small": True})
    assert shown.headers["content-type"] == "image/jpeg" and shown.headers["cache-control"] == "no-store"
    assert site.put(f"/api/images/own/{image}", json={"angle": "back", "color": "oq"}).json()["angle"] == "back"
    assert site.get(f"/api/products/{product}").json()["images"][0]["color"] == "oq"
    assert {row["id"]: row["image"] for row in site.get("/api/products").json()["items"]} == {product: image, twin: None}
    assert [row["id"] for row in site.get("/api/analytics").json()["quality"]["no_photo"]] == [twin]

    other = site.post(f"/api/products/{twin}/images", content=content).json()["id"]
    assert site.delete(f"/api/images/own/{image}").status_code == 204
    assert site.get(f"/api/images/own/{image}").status_code == 404
    assert site.get(f"/api/images/own/{other}").status_code == 200  # the shared file is still needed
    site.delete(f"/api/images/own/{other}")
    assert not list((world.settings.data_dir / "images").rglob("*.jpg"))


def test_photos_are_private(world):
    site = open_site(world)
    product = world.own_product("iPhone 13 128GB", 400)
    image = site.post(f"/api/products/{product}/images", content=encoded(drawing())).json()["id"]
    site.cookies.clear()
    assert site.get(f"/api/images/own/{image}").status_code == 401


async def test_review_shows_both_photos(world):
    name = "iPhone 13 128GB"
    product = world.own_product(name, 400, matched=name, confirmed=False)
    world.telegram.photos = {1: encoded(drawing())}
    await follow(world, msg(1, "A", photo=1))
    await world.service.fetch_images()
    with world.db.session() as session:
        post = session.scalar(select(Post))
        from analyst.db import Offer
        source = session.get(Source, post.source_id)
        session.add(Offer(post_id=post.id, competitor_id=source.competitor_id, content_hash=post.content_hash,
                          observed_at=NOW, name_raw=name, product_key="iphone 13 128gb", price=390, currency="USD",
                          data_status="review", verified=True, confidence=0.9))
    site = open_site(world)
    site.post(f"/api/products/{product}/images", content=encoded(drawing(3)))
    data = site.get("/api/review").json()
    pair = data["matches"][0]
    assert len(pair["own_images"]) == len(pair["their_images"]) == len(data["prices"][0]["images"]) == 1
    assert site.get(f"/api/images/post/{pair['their_images'][0]}").status_code == 200
    with world.db.session() as session:
        assert session.scalar(select(OwnProductImage.id))
