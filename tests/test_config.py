from __future__ import annotations

import logging

import pytest

from analyst.config import ConfigError, load_settings
from analyst.health import RedactingFormatter

from .conftest import API_HASH, BOT_TOKEN, OAUTH, make_settings


def test_defaults_and_hidden_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_CHANNELS", "9")  # shell variables must be ignored
    settings = make_settings(tmp_path)
    assert settings.max_llm_calls == 15 and settings.max_channels == 5
    assert [f"{t:%H:%M}" for t in settings.poll_times] == ["08:30", "14:00", "20:00"]
    assert settings.database_url.endswith("data/analyst.db")
    for secret in (OAUTH, BOT_TOKEN, API_HASH):
        assert secret not in repr(settings)


@pytest.mark.parametrize("key, value, hint", [
    ("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-api03-SECRETVALUE", "API key"),
    ("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-SECRET VALUE", "without spaces"),
    ("BOT_TOKEN", "SECRETVALUE", "BOT_TOKEN"),
    ("TELEGRAM_API_HASH", "SECRETVALUE", "TELEGRAM_API_HASH"),
    ("OWNER_ID", "", "OWNER_ID"),
    ("OWNER_ID", "1,2", "OWNER_ID"),
    ("MAX_LLM_CALLS_PER_DAY", "1", "at least 2"),
    ("MAX_CHANNELS", "16", "between 1 and 15"),
    ("POLL_TIMES", "1:00,2:00,3:00,4:00,5:00,6:00,7:00", "at most 6"),
    ("POLL_TIMES", "25:00", "HH:MM"),
    ("TIMEZONE", "Mars/Base", "TIMEZONE"),
    ("WEEKLY_REPORT", "monday", "mon 09:00"),
    ("QUIET_HOURS", "23:00", "QUIET_HOURS"),
])
def test_errors_name_the_key_but_not_the_value(tmp_path, key, value, hint):
    with pytest.raises(ConfigError) as error:
        make_settings(tmp_path, **{key: value})
    assert hint in str(error.value)
    assert "SECRET" not in str(error.value)


def test_off_values(tmp_path):
    settings = make_settings(tmp_path, DAILY_REPORT_TIME="off", QUIET_HOURS="off", MONTHLY_REPORT="off")
    assert settings.daily_report is None and settings.quiet_hours is None and settings.monthly_report is None


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_settings(tmp_path / ".env")


def test_logs_and_tracebacks_are_redacted(tmp_path):
    settings = make_settings(tmp_path)
    try:
        raise RuntimeError(f"failed with {OAUTH} and {BOT_TOKEN}")
    except RuntimeError:
        import sys

        record = logging.LogRecord("x", logging.ERROR, "", 0, "url /bot%s/", (BOT_TOKEN,), sys.exc_info())
    text = RedactingFormatter(settings.redact).format(record)
    assert OAUTH not in text and BOT_TOKEN not in text and "[REDACTED]" in text
