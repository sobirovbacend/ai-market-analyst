"""Website: sign-in, sessions, request protection and the home page data."""

from __future__ import annotations

import asyncio
import socket
from datetime import timedelta

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select

from analyst import __main__ as cli
from analyst.config import ConfigError
from analyst.db import Alert, AppUser, AuthEvent, LlmUsage, WebSession, set_state
from analyst.web import auth
from analyst.web.app import COOKIE, create_app
from analyst.web.server import WebServer

from .conftest import make_settings

PASSWORD = "to'g'ri-parol-1"
BASE = "http://localhost:8000"


@pytest.fixture
def site(world, tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<title>app</title>", encoding="utf-8")
    auth.set_password(world.db, "Admin", PASSWORD, world.clock())
    app = create_app(world.db, world.settings, clock=world.clock, static_dir=static)
    return TestClient(app, base_url=BASE)


def sign_in(client: TestClient, password: str = PASSWORD, username: str = "admin"):
    return client.post("/api/login", json={"username": username, "password": password})


def test_login_and_logout_really_end_the_session(site, world):
    reply = sign_in(site, username=" ADMIN ")
    assert reply.status_code == 200 and reply.json()["role"] == "owner"
    cookie = reply.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    token = site.cookies[COOKIE]
    with world.db.session() as session:
        assert token not in {row.token_hash for row in session.scalars(select(WebSession))}
        assert PASSWORD not in session.scalar(select(AppUser.password_hash))
    assert site.get("/api/me").status_code == 200

    assert site.post("/api/logout", headers={"x-csrf-token": reply.json()["csrf"]}).status_code == 204
    site.cookies.set(COOKIE, token)  # a stolen copy of the cookie is useless now
    assert site.get("/api/me").status_code == 401


def test_every_api_route_is_closed_by_default(site):
    def routes(items):
        for route in items:
            if isinstance(route, APIRoute):
                yield route.path, route.methods
            elif getattr(route, "routes", None):
                yield from routes(route.routes)

    known = {"/api/setup", "/api/login"}
    for path in ("/api/me", "/api/overview"):
        assert site.get(path).status_code == 401
    assert site.post("/api/logout").status_code == 401
    for path, methods in routes(site.app.routes):
        if path.startswith("/api") and path not in known:
            for method in methods:
                assert site.request(method, path).status_code == 401, path
    assert site.get("/api/unknown").status_code == 404
    assert site.get("/docs").text == "<title>app</title>"  # no API documentation page


def test_unknown_user_and_wrong_password_look_the_same(site):
    wrong, unknown = sign_in(site, "xato-parol-22"), sign_in(site, username="nobody")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def test_throttle_per_account_and_recovery(site, world):
    for _ in range(auth.MAX_USER_FAILURES):
        assert sign_in(site, "xato-parol-22").status_code == 401
    assert sign_in(site).status_code == 429  # even the right password waits
    world.clock.advance(minutes=16)
    assert sign_in(site).status_code == 200


def test_throttle_per_address(site):
    for index in range(auth.MAX_IP_FAILURES):
        assert sign_in(site, username=f"user{index}").status_code == 401
    assert sign_in(site).status_code == 429


def test_success_resets_the_failure_count(site):
    for _ in range(2):
        for _ in range(auth.MAX_USER_FAILURES - 1):
            assert sign_in(site, "xato-parol-22").status_code == 401
        assert sign_in(site).status_code == 200


def test_session_expiry(site, world):
    sign_in(site)
    for _ in range(5):  # activity keeps it alive ...
        world.clock.advance(days=5)
        assert site.get("/api/me").status_code == 200
    world.clock.advance(days=6)  # ... but only for 30 days in total
    assert site.get("/api/me").status_code == 401
    sign_in(site)
    world.clock.advance(days=8)
    assert site.get("/api/me").status_code == 401


def test_password_change_and_disabled_account_end_sessions(site, world):
    sign_in(site)
    auth.set_password(world.db, "admin", "yangi-parol-77", world.clock())
    assert site.get("/api/me").status_code == 401
    assert sign_in(site).status_code == 401
    assert sign_in(site, "yangi-parol-77").status_code == 200
    with world.db.session() as session:
        session.scalar(select(AppUser)).active = False
    assert site.get("/api/me").status_code == 401
    assert sign_in(site, "yangi-parol-77").status_code == 401


def test_cross_site_requests_are_refused(site):
    csrf = sign_in(site).json()["csrf"]
    assert site.post("/api/logout").status_code == 403
    assert site.post("/api/logout", headers={"x-csrf-token": "x"}).status_code == 403
    assert site.post("/api/logout", headers={"x-csrf-token": csrf, "origin": "https://evil.example"}).status_code == 403
    assert site.get("/api/me", headers={"host": "evil.example"}).status_code == 400
    assert site.post("/api/logout", headers={"x-csrf-token": csrf, "origin": BASE}).status_code == 204


def test_invalid_input_is_not_echoed(site):
    reply = site.post("/api/login", json={"username": "admin", "password": "maxfiy" * 100})
    assert reply.status_code == 422 and "maxfiy" not in reply.text


def test_headers(site):
    page, data = site.get("/"), site.get("/api/setup")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert data.headers["cache-control"] == "no-store" and data.json() == {"ready": True}


@pytest.mark.parametrize("name, password", [
    ("admin", "qisqa"), ("admin", "aaaaaaaaaaaa"), ("a b", PASSWORD), ("administrator", "Administrator")])
def test_weak_passwords_are_refused(world, name, password):
    with pytest.raises(auth.AuthError):
        auth.set_password(world.db, name, password, world.clock())
    assert not auth.has_users(world.db)


def test_auth_events_never_contain_the_password(site, world, caplog):
    sign_in(site, "xato-parol-22")
    sign_in(site)
    with world.db.session() as session:
        assert [e.kind for e in session.scalars(select(AuthEvent))] == ["password_set", "login_failed", "login_ok"]
    assert "parol" not in caplog.text


def test_overview(site, world):
    now = world.clock()
    world.source()
    world.own_product("iPhone 13", 6_000_000, matched="iphone 13", confirmed=False)
    with world.db.session() as session:
        session.add_all([
            Alert(kind="cheaper", severity="important", dedupe_key="a", created_at=now, payload={"percent": -8.5},
                  text="<b>⚠️ Raqobatchi bizdan arzon — A &amp; B</b>\nMahsulot: X\nManba: https://t.me/shop_x/5"),
            Alert(kind="promo", severity="info", dedupe_key="b", created_at=now - timedelta(days=2),
                  text="<b>🎁 Yangi aksiya — Y</b>\nManba: javascript:alert(1)"),
            Alert(kind="system", severity="important", dedupe_key="c", created_at=now, text="xato"),
            LlmUsage(purpose="extract", model="haiku", ok=True, created_at=now),
            LlmUsage(purpose="extract", model="haiku", ok=True, created_at=now - timedelta(days=2)),
        ])
    sign_in(site)
    data = site.get("/api/overview").json()
    assert data["today"]["cheaper"] == 1 and data["today"]["promo"] == 0
    assert (data["pending_matches"], data["own_products"], data["channels"]) == (1, 1, 1)
    assert data["claude"] == {"used": 1, "limit": 15, "paused_until": None}
    assert data["checked_today"] is False  # "no changes" must not be claimed without a check
    with world.db.session() as session:
        set_state(session, "last_poll_at", now.isoformat())
    assert site.get("/api/overview").json()["checked_today"] is True
    first, second = data["changes"]  # system messages are not market changes
    assert (first["title"], first["competitor"]) == ("Raqobatchi bizdan arzon", "A & B")
    assert first["details"] == ["Mahsulot: X"] and first["percent"] == -8.5
    assert first["url"] == "https://t.me/shop_x/5"
    assert second["url"] is None


def test_port_setting(tmp_path):
    assert make_settings(tmp_path).web_port == 8000
    assert make_settings(tmp_path, WEB_PORT="off").web_port is None
    with pytest.raises(ConfigError):
        make_settings(tmp_path, WEB_PORT="80")


async def test_server_listens_locally_and_reports_a_busy_port(world, make_world):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    settings = make_world(WEB_PORT=str(port)).settings
    first, second = WebServer(world.db, settings), WebServer(world.db, settings)
    first.start()
    with pytest.raises(OSError):
        second.start()
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(f"GET /api/me HTTP/1.1\r\nHost: localhost:{port}\r\nConnection: close\r\n\r\n".encode())
    assert b" 401 " in await asyncio.wait_for(reader.readline(), 5)
    writer.close()
    await asyncio.wait_for(first.stop(), 10)


async def test_run_serves_the_website_next_to_the_bot(make_world, monkeypatch):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        settings = make_world(WEB_PORT=str(port)).settings
        seen = []

        async def bot(_settings, _service):
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.close()
                seen.append("website")
            except OSError:
                seen.append("no website")
            return 0

        monkeypatch.setattr(cli, "run_bot", bot)
        assert await cli.run(settings) == 0  # the port is taken: the bot runs anyway
    assert await cli.run(settings) == 0
    assert seen == ["no website", "website"]
