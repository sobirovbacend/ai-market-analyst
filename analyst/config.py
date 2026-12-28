"""Settings loading.

Settings come only from the ``.env`` file (read with ``dotenv_values``); shell
variables are ignored and nothing is written to ``os.environ``. Error messages
name the variable but never contain its value.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import time
from pathlib import Path
from typing import Mapping, Optional
from zoneinfo import ZoneInfo

from dotenv import dotenv_values

PROJECT_DIR = Path(__file__).resolve().parent.parent
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MAX_POLLS_PER_DAY = 6
MAX_CHANNELS_LIMIT = 15
REDACTED = "[REDACTED]"

_BOT_TOKEN_RE = re.compile(r"^\d+:[A-Za-z0-9_-]+$")
_API_HASH_RE = re.compile(r"^[0-9a-fA-F]{32}$")
_SECRET_PATTERNS = re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}|\b\d{6,12}:[A-Za-z0-9_-]{30,}")


class ConfigError(Exception):
    """Invalid or missing configuration. Never contains secret values."""


@dataclass(frozen=True)
class WeeklyTime:
    weekday: int  # 0 = Monday
    at: time


@dataclass(frozen=True)
class MonthlyTime:
    day: int
    at: time


@dataclass(frozen=True)
class Settings:
    api_id: int = field(repr=False)
    api_hash: str = field(repr=False)
    bot_token: str = field(repr=False)
    owner_id: int
    oauth_token: str = field(repr=False)
    session_path: Path
    claude_bin: str
    model_extract: str
    model_report: str
    max_llm_calls: int
    database_url: str = field(repr=False)  # may contain a PostgreSQL password
    timezone: str
    poll_times: tuple[time, ...]
    max_channels: int
    backfill_days: int
    extract_backfill_days: int
    price_change_percent: float
    daily_report: Optional[time]
    weekly_report: Optional[WeeklyTime]
    monthly_report: Optional[MonthlyTime]
    quiet_hours: Optional[tuple[time, time]]
    data_dir: Path
    web_port: Optional[int] = 8000  # None = the website is off
    stale_days: int = 14  # older prices are history, not the current market
    suspicious_percent: float = 40.0  # further from the usual price: a person checks it first
    min_market_prices: int = 3
    min_market_competitors: int = 2
    image_days: int = 14  # photos of posts up to this old are downloaded
    image_keep_days: int = 90  # then the photo file of a competitor's post is deleted

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def redact(self, text: str) -> str:
        """Remove every known secret (and anything that looks like one)."""
        for secret in (self.oauth_token, self.bot_token, self.api_hash):
            if secret:
                text = text.replace(secret, REDACTED)
        return _SECRET_PATTERNS.sub(REDACTED, text)


def find_claude(configured: str = "") -> str:
    """CLAUDE_BIN, then PATH, then ~/.local/bin."""
    if configured:
        return configured
    found = shutil.which("claude")
    if found:
        return found
    local = Path.home() / ".local" / "bin"
    for name in ("claude.exe", "claude"):
        if (local / name).exists():
            return str(local / name)
    return str(local / "claude")


def _parse_time(key: str, raw: str) -> time:
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw.strip())
    if not match or int(match[1]) > 23 or int(match[2]) > 59:
        raise ConfigError(f"{key}: time must look like HH:MM")
    return time(int(match[1]), int(match[2]))


def _is_off(raw: str) -> bool:
    return raw.strip().lower() == "off"


def _oauth_token(raw: str) -> str:
    if not raw:
        raise ConfigError("CLAUDE_CODE_OAUTH_TOKEN is empty")
    if raw.startswith("sk-ant-api"):
        raise ConfigError(
            "CLAUDE_CODE_OAUTH_TOKEN: this is an API key, not a subscription token "
            "(bu API kalit, obuna tokeni emas). Run `claude setup-token`."
        )
    if not raw.startswith("sk-ant-oat") or any(ch.isspace() for ch in raw):
        raise ConfigError(
            "CLAUDE_CODE_OAUTH_TOKEN must start with sk-ant-oat and be on one line without spaces"
        )
    return raw


def load_settings(
    env_file: Path | str = PROJECT_DIR / ".env",
    *,
    overrides: Optional[Mapping[str, str]] = None,
) -> Settings:
    env_path = Path(env_file)
    if not env_path.exists():
        raise ConfigError(".env not found. Create it: Copy-Item .env.example .env")
    values = dict(dotenv_values(env_path, interpolate=False))
    values.update(overrides or {})
    base = env_path.resolve().parent

    def get(key: str, default: str = "") -> str:
        return (values.get(key) or "").strip() or default

    def required(key: str) -> str:
        value = get(key)
        if not value:
            raise ConfigError(f"{key} is empty")
        return value

    def integer(key: str, default: Optional[int], low: int, high: Optional[int] = None) -> int:
        raw = get(key) if default is not None else required(key)
        if not raw:
            return default  # type: ignore[return-value]
        if not raw.isdigit():
            raise ConfigError(f"{key} must be a whole number")
        number = int(raw)
        if number < low or (high is not None and number > high):
            limit = f"between {low} and {high}" if high is not None else f"at least {low}"
            raise ConfigError(f"{key} must be {limit}")
        return number

    api_hash = required("TELEGRAM_API_HASH")
    if not _API_HASH_RE.match(api_hash):
        raise ConfigError("TELEGRAM_API_HASH must be 32 hexadecimal characters")
    bot_token = required("BOT_TOKEN")
    if not _BOT_TOKEN_RE.match(bot_token):
        raise ConfigError("BOT_TOKEN must look like <digits>:<text> from @BotFather")

    timezone = get("TIMEZONE", "Asia/Tashkent")
    try:
        ZoneInfo(timezone)
    except Exception:
        raise ConfigError("TIMEZONE is not a valid zone name, e.g. Asia/Tashkent") from None

    polls = sorted({_parse_time("POLL_TIMES", p) for p in get("POLL_TIMES", "08:30,14:00,20:00").split(",")})
    if len(polls) > MAX_POLLS_PER_DAY:
        raise ConfigError(f"POLL_TIMES: at most {MAX_POLLS_PER_DAY} times per day")

    def percentage(key: str, default: str) -> float:
        try:
            value = float(get(key, default).replace(",", "."))
        except ValueError:
            raise ConfigError(f"{key} must be a number") from None
        if not 0 < value <= 100:
            raise ConfigError(f"{key} must be between 0 and 100")
        return value

    daily_raw = get("DAILY_REPORT_TIME", "09:00")
    daily = None if _is_off(daily_raw) else _parse_time("DAILY_REPORT_TIME", daily_raw)

    weekly_raw = get("WEEKLY_REPORT", "mon 09:00").lower()
    weekly = None
    if not _is_off(weekly_raw):
        parts = weekly_raw.split()
        if len(parts) != 2 or parts[0] not in WEEKDAYS:
            raise ConfigError("WEEKLY_REPORT must look like: mon 09:00")
        weekly = WeeklyTime(WEEKDAYS.index(parts[0]), _parse_time("WEEKLY_REPORT", parts[1]))

    monthly_raw = get("MONTHLY_REPORT", "1 09:00").lower()
    monthly = None
    if not _is_off(monthly_raw):
        parts = monthly_raw.split()
        if len(parts) != 2 or not parts[0].isdigit() or not 1 <= int(parts[0]) <= 28:
            raise ConfigError("MONTHLY_REPORT must look like: 1 09:00 (day 1-28)")
        monthly = MonthlyTime(int(parts[0]), _parse_time("MONTHLY_REPORT", parts[1]))

    quiet_raw = get("QUIET_HOURS", "23:00-08:00")
    quiet = None
    if not _is_off(quiet_raw):
        parts = quiet_raw.split("-")
        if len(parts) != 2:
            raise ConfigError("QUIET_HOURS must look like: 23:00-08:00")
        quiet = (_parse_time("QUIET_HOURS", parts[0]), _parse_time("QUIET_HOURS", parts[1]))

    session_path = Path(get("TELETHON_SESSION", "data/reader.session"))
    if not session_path.is_absolute():
        session_path = base / session_path

    database_url = get("DATABASE_URL", "sqlite:///data/analyst.db")
    prefix = "sqlite:///"
    if database_url.startswith(prefix) and ":memory:" not in database_url:
        db_path = Path(database_url[len(prefix):])
        if not db_path.is_absolute():
            db_path = base / db_path
        database_url = prefix + db_path.as_posix()

    web_port = None if _is_off(get("WEB_PORT", "8000")) else integer("WEB_PORT", 8000, 1024, 65535)

    return Settings(
        api_id=integer("TELEGRAM_API_ID", None, 1),
        api_hash=api_hash,
        bot_token=bot_token,
        owner_id=integer("OWNER_ID", None, 1),
        oauth_token=_oauth_token(get("CLAUDE_CODE_OAUTH_TOKEN")),
        session_path=session_path,
        claude_bin=find_claude(get("CLAUDE_BIN")),
        model_extract=get("MODEL_EXTRACT", "haiku"),
        model_report=get("MODEL_REPORT", "sonnet"),
        max_llm_calls=integer("MAX_LLM_CALLS_PER_DAY", 15, 2),
        database_url=database_url,
        timezone=timezone,
        poll_times=tuple(polls),
        max_channels=integer("MAX_CHANNELS", 5, 1, MAX_CHANNELS_LIMIT),
        backfill_days=integer("BACKFILL_DAYS", 30, 1, 365),
        extract_backfill_days=integer("EXTRACT_BACKFILL_DAYS", 7, 0, 365),
        price_change_percent=percentage("PRICE_CHANGE_PERCENT", "5"),
        daily_report=daily,
        weekly_report=weekly,
        monthly_report=monthly,
        quiet_hours=quiet,
        data_dir=base / "data",
        web_port=web_port,
        stale_days=integer("STALE_DAYS", 14, 1, 365),
        suspicious_percent=percentage("SUSPICIOUS_PERCENT", "40"),
        min_market_prices=integer("MIN_MARKET_PRICES", 3, 1, 50),
        min_market_competitors=integer("MIN_MARKET_COMPETITORS", 2, 1, 15),
        image_days=integer("IMAGE_DAYS", 14, 0, 90),
        image_keep_days=integer("IMAGE_KEEP_DAYS", 90, 1, 3650),
    )
