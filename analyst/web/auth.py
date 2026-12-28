"""Accounts, sessions and login throttling of the website.

Sessions live in the database, so signing out or changing the password really ends them.
The cookie holds a random token; only its SHA-256 is stored.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import delete, func, select

from ..db import AppUser, AuthEvent, Database, WebSession

log = logging.getLogger(__name__)
IDLE_LIMIT = timedelta(days=7)
ABSOLUTE_LIMIT = timedelta(days=30)
TOUCH_EVERY = timedelta(minutes=5)
THROTTLE_WINDOW = timedelta(minutes=15)
MAX_USER_FAILURES = 5
MAX_IP_FAILURES = 20
MIN_PASSWORD, MAX_PASSWORD = 10, 200
_USERNAME_RE = re.compile(r"[a-z0-9._-]{3,50}")

# OWASP's Argon2id setting for little memory: the default 64 MB per sign-in fails on a full laptop.
_hasher = PasswordHasher(time_cost=2, memory_cost=19 * 1024, parallelism=1)
# Verified for unknown names too, so the response time does not reveal which names exist.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))
# One password check at a time: the failure count stays exact and memory use small.
_login_lock = threading.Lock()


class AuthError(Exception):
    """``str(exc)`` is Uzbek text for the user."""


class WrongCredentials(AuthError):
    pass


class TooManyAttempts(AuthError):
    pass


@dataclass(frozen=True)
class Principal:
    user_id: int
    username: str
    role: str
    csrf: str


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def csrf_token(token: str) -> str:
    return hmac.new(token.encode(), b"csrf", hashlib.sha256).hexdigest()


def normalize_username(raw: str) -> str:
    return raw.strip().lower()


def set_password(db: Database, username: str, password: str, now: datetime) -> str:
    """Create the account or change its password, and end all its sessions."""
    name = normalize_username(username)
    if not _USERNAME_RE.fullmatch(name):
        raise AuthError("Login 3-50 belgi bo'lsin: lotin harflari, raqam, nuqta, chiziqcha.")
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise AuthError(f"Parol kamida {MIN_PASSWORD} ta belgidan iborat bo'lsin.")
    if password.lower() == name or len(set(password)) < 4:
        raise AuthError("Parol juda oddiy. Boshqasini tanlang.")
    hashed = _hasher.hash(password)
    with db.session() as session:
        user = session.scalar(select(AppUser).where(AppUser.username == name))
        if user:
            user.password_hash = hashed
            session.execute(delete(WebSession).where(WebSession.user_id == user.id))
        else:
            session.add(AppUser(username=name, password_hash=hashed, role="owner", created_at=now))
        # Also resets the failure count: whoever runs this command owns the computer.
        session.add(AuthEvent(kind="password_set", username=name, created_at=now))
    log.info("Website password set for %s", name)
    return name


def has_users(db: Database) -> bool:
    with db.session() as session:
        return session.scalar(select(AppUser.id).limit(1)) is not None


def _verify(hashed: str, password: str) -> bool:
    try:
        return _hasher.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


def login(db: Database, username: str, password: str, ip: str, now: datetime) -> str:
    """Return a new session token or raise ``AuthError``."""
    name = normalize_username(username)[:50]
    with _login_lock:
        with db.session() as session:
            since = now - THROTTLE_WINDOW
            reset = session.scalar(select(func.max(AuthEvent.id)).where(
                AuthEvent.username == name, AuthEvent.kind.in_(("login_ok", "password_set")))) or 0
            failed = select(func.count()).select_from(AuthEvent).where(AuthEvent.kind == "login_failed")
            by_user = session.scalar(failed.where(
                AuthEvent.username == name, AuthEvent.created_at > since, AuthEvent.id > reset))
            by_ip = session.scalar(failed.where(AuthEvent.ip == ip, AuthEvent.created_at > since))
            user = session.scalar(select(AppUser).where(AppUser.username == name))
        if by_user >= MAX_USER_FAILURES or by_ip >= MAX_IP_FAILURES:
            log.warning("Website login throttled: user=%r ip=%s", name, ip)
            raise TooManyAttempts("Juda ko'p noto'g'ri urinish. 15 daqiqadan keyin qayta urinib ko'ring.")
        valid = _verify(user.password_hash if user else _DUMMY_HASH, password)
        ok = bool(valid and user and user.active)
        token = secrets.token_urlsafe(32)
        with db.session() as session:
            session.add(AuthEvent(kind="login_ok" if ok else "login_failed", username=name, ip=ip, created_at=now))
            if ok:
                session.execute(delete(WebSession).where(
                    (WebSession.last_seen_at < now - IDLE_LIMIT) | (WebSession.created_at < now - ABSOLUTE_LIMIT)))
                session.add(WebSession(token_hash=_hash(token), user_id=user.id, created_at=now, last_seen_at=now))
    log.info("Website login %s: user=%r ip=%s", "ok" if ok else "failed", name, ip)
    if not ok:
        raise WrongCredentials("Login yoki parol noto'g'ri.")
    return token


def authenticate(db: Database, token: Optional[str], now: datetime) -> Optional[Principal]:
    """Who the cookie belongs to. Role and state are read from the account on every request."""
    if not token:
        return None
    with db.session() as session:
        row = session.get(WebSession, _hash(token))
        if row is None:
            return None
        if (now - row.last_seen_at > IDLE_LIMIT or now - row.created_at > ABSOLUTE_LIMIT or not row.user.active):
            session.delete(row)
            return None
        if now - row.last_seen_at > TOUCH_EVERY:
            row.last_seen_at = now
        return Principal(row.user.id, row.user.username, row.user.role, csrf_token(token))


def logout(db: Database, token: str, principal: Principal, ip: str, now: datetime) -> None:
    with db.session() as session:
        session.execute(delete(WebSession).where(WebSession.token_hash == _hash(token)))
        session.add(AuthEvent(kind="logout", username=principal.username, ip=ip, created_at=now))
