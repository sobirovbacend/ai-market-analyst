"""API of the market pages: products, import, review, sources, analytics, reports."""

from __future__ import annotations

import io
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import select

from analyst.db import AppUser, Offer, OwnProduct, ProductMatch, Report, Source
from analyst.quality import REVIEW
from analyst.reports import AI_TITLE, FACTS_TITLE
from analyst.web import auth
from analyst.web.app import create_app
from analyst.web.reportview import parse_report

from .conftest import NOW

IPHONE = "iPhone 13 Pro 128GB"
FORM = {"name": "iPhone 13 Pro", "category": "smartfon", "price": "400", "currency": "USD", "storage": "128",
        "condition": "ishlatilgan"}


def open_site(world, service=None):
    auth.set_password(world.db, "admin", "sinov-paroli-1", world.clock())
    client = TestClient(create_app(world.db, world.settings, service, clock=world.clock), base_url="http://localhost:8000")
    reply = client.post("/api/login", json={"username": "admin", "password": "sinov-paroli-1"})
    client.headers["x-csrf-token"] = reply.json()["csrf"]
    return client


@pytest.fixture
def site(world):
    return open_site(world)


def usd(price: float, **values):
    return {"name": IPHONE, "price": price, "currency": "USD"} | values


def fill_market(world) -> int:
    product = world.own_product(IPHONE, 440, matched=IPHONE, currency="USD")
    first, second = world.source("A", "a_shop", cid=1), world.source("B", "b_shop", cid=2)
    world.post(first, 1, offers=[usd(380)])
    world.post(first, 2, offers=[usd(400)])
    world.post(second, 1, offers=[usd(420)])
    return product


def test_product_life(site, world):
    world.post(world.source(), 1, offers=[usd(390)])
    created = site.post("/api/products", json=FORM)
    assert created.status_code == 201
    data = created.json()
    assert (data["name"], data["storage"], data["condition"], data["missing"]) == ("iPhone 13 Pro 128GB", "128gb", "used", [])
    assert len(site.get("/api/review").json()["matches"]) == 1  # a sure pair is proposed without AI
    assert not world.llm.calls

    assert site.post("/api/products", json=FORM).status_code == 409
    assert site.post("/api/products", json=FORM | {"condition": "yangi"}).status_code == 201
    url = f"/api/products/{data['id']}"
    assert site.put(url, json=FORM | {"price": "380"}).status_code == 200
    detail = site.get(url).json()
    assert [row["price"] for row in detail["own_history"]] == [400, 380]
    assert site.post(url + "/archive", json={"archived": True}).status_code == 200
    assert site.get("/api/products").json()["total"] == 1
    assert site.get("/api/products", params={"archived": True}).json()["total"] == 1
    assert site.get("/api/products/999").status_code == 404


@pytest.mark.parametrize("change, message", [
    ({"price": ""}, "narx yo'q"), ({"price": "arzon"}, "narx noto'g'ri"), ({"currency": ""}, "valyuta yo'q"),
    ({"category": " "}, "kategoriya yo'q"), ({"condition": "zo'r"}, "holat noto'g'ri"), ({"storage": "katta"}, "xotira"),
    ({"name": "iPhone 13 256GB"}, "har xil"), ({"cost": "-5"}, "tannarx")])
def test_wrong_form_values_are_explained(site, change, message):
    reply = site.post("/api/products", json=FORM | change)
    assert reply.status_code == 422 and message in reply.json()["detail"]


def test_renaming_a_product_asks_about_its_matches_again(site, world):
    product = world.own_product(IPHONE, 400, matched=IPHONE, currency="USD")
    assert site.put(f"/api/products/{product}", json=FORM | {"name": "iPhone 13 Pro Max"}).status_code == 200
    with world.db.session() as session:
        assert not session.scalar(select(ProductMatch.confirmed).order_by(ProductMatch.id))


def test_search_treats_wildcards_as_text(site, world):
    world.own_product(IPHONE, 400)
    assert site.get("/api/products", params={"q": "13 iphone"}).json()["total"] == 1
    assert site.get("/api/products", params={"q": "%"}).json()["total"] == 0


def test_import_shows_a_preview_before_writing(site, world):
    world.own_product(IPHONE, 400, currency="USD")
    content = ("nomi,kategoriya,narx,valyuta,xotira,holat\n"
               "iPhone 13 Pro,smartfon,390,USD,128,ishlatilgan\nGalaxy A55,smartfon,300,USD,128,yangi\n"
               "Galaxy A55,smartfon,310,USD,128,yangi\nRedmi 13,smartfon,arzon,USD,128,yangi\n").encode()
    headers = {"x-filename": "mahsulot%20lar.csv"}
    plan = site.post("/api/import/preview", content=content, headers=headers).json()
    assert plan["counts"] == {"add": 1, "update": 1, "same": 0, "error": 2}
    assert any("narx: 400 → 390" in change for row in plan["rows"] for change in row["changes"])
    assert site.get("/api/products").json()["total"] == 1
    assert site.post("/api/import", content=content, headers=headers).json() == {"added": 1, "updated": 1, "skipped": 2}
    assert site.get("/api/products").json()["total"] == 2
    assert site.post("/api/import", content=b"x", headers={"x-filename": "a.exe"}).status_code == 422
    assert site.post("/api/import", content=b"x" * (5 * 1024 * 1024 + 1), headers=headers).status_code == 413


def test_detail_explains_every_price(site, world):
    product = fill_market(world)
    world.post(world.source("C", "c_shop", cid=3), 1, offers=[usd(500, condition="new")])
    data = site.get(f"/api/products/{product}").json()
    assert data["market"] == {"count": 3, "competitors": 2, "low": 380, "median": 400, "high": 420, "enough": True,
                              "percent": 10}
    assert {tuple(row["reasons"]) for row in data["listings"]} == {(), ("holat boshqa",)}
    assert all(row["url"].startswith("https://t.me/") for row in data["listings"])


def test_review_decisions(site, world):
    world.own_product(IPHONE, 400, matched=IPHONE, confirmed=False, currency="USD")
    source = world.source()
    world.post(source, 1, offers=[usd(90, data_status=REVIEW, review_reason="shubhali")])
    waiting = site.get("/api/review").json()
    match, price = waiting["matches"][0]["id"], waiting["prices"][0]["id"]
    assert waiting["prices"][0]["reason"] == "shubhali"
    assert site.post(f"/api/review/matches/{match}", json={"decision": "same"}).status_code == 204
    assert site.post(f"/api/review/prices/{price}", json={"decision": "fix"}).status_code == 422
    assert site.post(f"/api/review/prices/{price}", json={"decision": "fix", "price": 390, "currency": "USD"}).status_code == 204
    after = site.get("/api/review").json()
    assert after["matches"] == after["prices"] == []
    assert after["decided_matches"][0]["same"] and after["decided_prices"][0]["old_price"] == 90
    assert site.post(f"/api/review/matches/{match}", json={"decision": "undo"}).status_code == 204
    assert site.post(f"/api/review/prices/{price}", json={"decision": "undo"}).status_code == 204
    again = site.get("/api/review").json()
    assert len(again["matches"]) == len(again["prices"]) == 1
    assert site.post("/api/review/matches/999", json={"decision": "same"}).status_code == 404


def test_analytics_and_export(site, world):
    product = fill_market(world)
    world.own_product("iPhone 14 128GB", 500, condition="", currency="USD")
    world.post(world.source("D", "d_shop", cid=4), 1, offers=[{"name": "=HYPERLINK(1) Poco X6 256GB", "price": 250, "currency": "USD"},
                                                          usd(410, name="iPhone 13 Pro 128 GB")])
    data = site.get("/api/analytics").json()
    assert [row["id"] for row in data["positions"]] == [product]
    assert data["waiting"][0]["reason"] == "missing"
    assert [row["price"] for row in data["assortment"]["missing"]] == [250]
    assert data["quality"]["prices"] == 5
    reply = site.get("/api/export.xlsx")
    book = load_workbook(io.BytesIO(reply.content))
    assert book["Narx pozitsiyasi"].max_row == 3 and book["Raqobatchi narxlari"].max_row == 5
    assert all(cell.data_type != "f" for page in book for row in page.iter_rows() for cell in row)


def test_analytics_charts(site, world):
    product = fill_market(world)
    cheap = world.own_product("iPhone 14 128GB", 270, matched="iPhone 14 128GB", currency="USD")
    source = world.source("D", "d_shop", cid=4)
    world.post(source, 1, offers=[usd(300, name="iPhone 14 128GB"), usd(500, name="Poco X6 256GB")])
    world.post(source, 2, offers=[usd(450, name="Poco X6 512GB")])
    data = site.get("/api/analytics").json()
    first, second = data["compared"]  # the dearest of ours comes first
    assert (first["id"], first["gap"], first["percent_from_low"]) == (product, 60, 15.8)
    assert [(price["amount"], price["percent"]) for price in first["prices"]] == [(380, 0), (400, 5.3), (420, 10.5)]
    assert (second["id"], second["gap"], second["percent_from_low"]) == (cheap, -30, -10)  # one price is enough here
    assert (data["compared_total"], data["cheapest_total"]) == (2, 1)
    models = {row["name"]: row for row in data["assortment"]["models"]["items"]}
    assert models["Poco X6"] == {"name": "Poco X6", "posts": 2, "ours": False, "low": 450, "high": 500, "currency": "USD"}
    assert models["iPhone 13 Pro"]["ours"] and models["iPhone 13 Pro"]["posts"] == 3
    assert len(data["daily_posts"]) == 30 and sum(day["posts"] for day in data["daily_posts"]) == 5


def test_empty_analytics(site):
    data = site.get("/api/analytics").json()
    assert data["compared"] == [] and data["assortment"]["models"] == {"items": [], "total": 0, "since": None}
    assert {day["posts"] for day in data["daily_posts"]} == {0}


def test_text_from_posts_never_becomes_a_formula(site, world):
    world.own_product(IPHONE, 400, matched="=1+1 iPhone", currency="USD")
    world.post(world.source(), 1, offers=[usd(390, name="=1+1 iPhone")])
    book = load_workbook(io.BytesIO(site.get("/api/export.xlsx").content))
    cell = book["Raqobatchi narxlari"]["C2"]
    assert cell.value == "=1+1 iPhone" and cell.data_type != "f"


def test_a_viewer_can_only_read(site, world):
    with world.db.session() as session:
        session.scalar(select(AppUser)).role = "viewer"
    assert site.get("/api/products").status_code == 200
    assert site.post("/api/products", json=FORM).status_code == 403
    assert site.post("/api/logout").status_code == 204


def test_sources_can_be_paused_within_the_limit(site, world):
    source = world.source()
    assert site.post(f"/api/sources/{source}/active", json={"active": False}).status_code == 204
    assert site.get("/api/sources").json()["items"][0]["active"] is False
    for index in range(world.settings.max_channels):
        world.source(f"S{index}", f"s_{index}", cid=100 + index)
    assert site.post(f"/api/sources/{source}/active", json={"active": True}).status_code == 409


def test_website_alone_explains_what_needs_the_bot(site):
    assert "analyst run" in site.post("/api/sources", json={"link": "@kanal"}).json()["detail"]
    assert site.post("/api/reports", json={"kind": "daily"}).status_code == 409


def wait_for(read, seconds: float = 5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = read()
        if value and value["state"] != "running":
            return value
        time.sleep(0.02)
    raise AssertionError("the job did not finish")


def test_jobs_run_in_the_background(world):
    from analyst.service import AddError

    async def add_channel(link, name, own=False):
        if link == "bad":
            raise AddError("Bunday ochiq kanal topilmadi.")
        return SimpleNamespace(handle="kanal"), 3

    async def nothing():
        return None

    async def report(kind):
        with world.db.session() as session:
            row = Report(kind=kind, period_start=NOW, period_end=NOW, text="x", created_at=NOW)
            session.add(row)
            session.flush()
            return SimpleNamespace(id=row.id)

    service = SimpleNamespace(add_channel=add_channel, extract=nothing, match=nothing, collect_images=nothing, update_rates=nothing, report=report)
    with open_site(world, service) as site:
        for link, state, text in (("bad", "failed", "topilmadi"), ("@kanal", "done", "3 ta post")):
            assert site.post("/api/sources", json={"link": link}).status_code == 202
            job = wait_for(lambda: site.get("/api/sources").json()["job"])
            assert job["state"] == state and text in job["message"]
        assert site.post("/api/reports", json={"kind": "daily"}).status_code == 202
        job = wait_for(lambda: site.get("/api/reports").json()["jobs"]["daily"])
        assert site.get(f"/api/reports/{job['message']}").json()["title"]


async def test_report_page_separates_facts_from_ai(world):
    source = world.source()
    world.post(source, 1, text="Aksiya <b>zo'r</b>", offers=[usd(390)])
    world.llm.replies = [{"insights": [{"text": "Narx <past>", "confidence": "past", "facts": ["F1"]}], "recommendations": []}]
    report = await world.service.report("daily")
    sections = parse_report(report.text)
    assert [section["kind"] for section in sections][:2] == ["facts", "ai"]
    facts, ai = sections[0]["blocks"], sections[1]["blocks"]
    assert all(block["url"].startswith("https://t.me/") for block in facts if block["type"] == "item")
    assert any(block["text"] == "Narx <past>" and "Ishonchlilik: past" in block["note"] for block in ai)
    assert "<b>" not in str(sections) and FACTS_TITLE and AI_TITLE
    with world.db.session() as session:
        assert session.scalar(select(Offer.id)) and not session.scalar(select(OwnProduct.id)) and session.scalar(select(Source.id))
