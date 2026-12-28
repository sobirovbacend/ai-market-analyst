"""Claude access through the Claude Code CLI (``claude -p``) and a subscription token.

* no shell; post texts go through stdin only, the system prompt through a temp file;
* the child environment has no API key, bot token or Telegram secrets;
* tools, MCP servers, plugins, hooks, skills and settings files are disabled;
* one process at a time, a daily call budget and a persistent usage-limit pause.

To move to the Anthropic API later, implement ``LLM.complete_json``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import signal
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Protocol, TypeVar
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from .config import REDACTED, Settings
from .db import Database, LlmUsage, get_state, get_time_state, set_state, utcnow
from .lock import FileLock

log = logging.getLogger(__name__)
T = TypeVar("T")

DEFAULT_TIMEOUT = 180.0
LIMIT_COOLDOWN = timedelta(minutes=60)
MAX_LIMIT_PAUSE = timedelta(days=8)
PURPOSE_DAILY = "report_daily"

# Built-in plugins of Claude Code 2.1.337 (`plugins` in the stream-json init event).
BUILTIN_PLUGINS = (
    "cc-plugin-agents-md@builtin",
    "cc-plugin-telemetry@builtin",
    "cc-plugin-privacy@builtin",
    "cc-plugin-plugin-authoring@builtin",
    "cc-plugin-verbs@builtin",
    # newer versions
    "cc-plugin-flag@builtin",
    "cc-plugin-flag-gate@builtin",
)
CLI_SETTINGS = {"disableAllHooks": True, "enabledPlugins": {name: False for name in BUILTIN_PLUGINS}}

_LIMIT_RE = re.compile(r"usage limit|hit your .{0,20}limit|limit reached|rate[ _-]?limit|\b429\b", re.I)
_AUTH_RE = re.compile(r"not logged in|/login|invalid api key|authenticat|unauthori[sz]ed|oauth token", re.I)
_EPOCH_RE = re.compile(r"\|(\d{10})\b")
_RESET_RE = re.compile(
    r"resets?\s+(?:at\s+)?(?:(?P<mon>[A-Z][a-z]{2})[a-z]*\s+(?P<day>\d{1,2})(?:,|\s+at)?\s+)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)?(?:\s*\((?P<tz>[A-Za-z_/+-]+)\))?",
    re.I,
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


class LLMError(Exception):
    """Base class. Messages are redacted and safe to log."""


class LLMTimeout(LLMError):
    pass


class LLMAuthError(LLMError):
    pass


class LLMInvalidOutput(LLMError):
    """The reply was not valid JSON for this request, even after one retry."""


class LLMUnavailable(LLMError):
    """No call was allowed or possible now; try again later."""


class LLMBudgetExceeded(LLMUnavailable):
    pass


class LLMLimitError(LLMUnavailable):
    def __init__(self, message: str, resets_at: Optional[datetime] = None) -> None:
        super().__init__(message)
        self.resets_at = resets_at


class LLM(Protocol):
    async def complete_json(
        self, system: str, user: str, model: str, *, purpose: str, validate: Callable[[Any], T]
    ) -> T: ...


@dataclass(frozen=True)
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


def child_env(base: Mapping[str, str], oauth_token: str) -> dict[str, str]:
    """The environment for ``claude`` without secrets or parent-session variables."""
    env = {}
    for key, value in base.items():
        name = key.upper()
        if name.startswith(("ANTHROPIC_", "TELEGRAM_", "TELETHON_")) or name in ("BOT_TOKEN", "CLAUDECODE", "DATABASE_URL"):
            continue
        # Covers CLAUDE_CODE_ENTRYPOINT / _SIMPLE / _USE_* / _OAUTH_TOKEN of a parent session.
        if name.startswith("CLAUDE_CODE_") and name != "CLAUDE_CODE_GIT_BASH_PATH":
            continue
        env[key] = value
    env["CLAUDE_CODE_OAUTH_TOKEN"] = oauth_token
    env["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] = "1"
    env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
    return env


def parse_reset(text: str, now: datetime) -> Optional[datetime]:
    """'...|1760000000' or 'resets 3pm (Asia/Tashkent)' or 'resets Dec 28, 3pm'."""
    match = _EPOCH_RE.search(text)
    if match:
        result = datetime.fromtimestamp(int(match[1]), timezone.utc)
    else:
        match = _RESET_RE.search(text)
        if not match:
            return None
        try:
            zone = ZoneInfo(match["tz"]) if match["tz"] else None
        except Exception:
            zone = None
        local = now.astimezone(zone)  # None = this machine's zone
        hour = int(match["hour"])
        if match["ampm"]:
            hour = hour % 12 + (12 if match["ampm"].lower() == "pm" else 0)
        try:
            result = local.replace(hour=hour, minute=int(match["minute"] or 0), second=0, microsecond=0)
            if match["mon"]:
                month = _MONTHS.index(match["mon"].lower()) + 1
                result = result.replace(month=month, day=int(match["day"]))
                if result < local - timedelta(days=30):
                    result = result.replace(year=result.year + 1)
            elif result <= local:
                result += timedelta(days=1)
        except ValueError:
            return None
        result = result.astimezone(timezone.utc)
    return result if now < result <= now + MAX_LIMIT_PAUSE else None


def classify(message: str, status: Optional[int], now: datetime) -> LLMError:
    message = message.strip()[:500] or "no output"
    if status == 429 or _LIMIT_RE.search(message):
        return LLMLimitError(f"Claude usage limit: {message}", parse_reset(message, now))
    if status in (401, 403) or _AUTH_RE.search(message):
        return LLMAuthError(f"Claude rejected the subscription token: {message}")
    return LLMError(f"Claude CLI failed: {message}")


def added_plugins(plugins: Any) -> list[Any]:
    """Plugins somebody installed. The ones shipped inside Claude Code change with its version and are harmless."""
    return [item for item in plugins or []
            if not (isinstance(item, dict) and item.get("path") == "builtin" and str(item.get("source", "")).endswith("@builtin"))]


def parse_json_reply(text: str) -> Any:
    text = text.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, re.S)
    try:
        return json.loads(fenced[1] if fenced else text)
    except ValueError as exc:
        raise ValueError(f"not valid JSON: {exc}") from None


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except ProcessLookupError:
        pass


class ClaudeCLI:
    """Runs one ``claude -p`` process and returns its text."""

    def __init__(
        self, claude_bin: str, oauth_token: str, workdir: Path, *,
        timeout: float = DEFAULT_TIMEOUT, clock: Callable[[], datetime] = utcnow,
    ) -> None:
        self.claude_bin = claude_bin
        self._token = oauth_token
        self.workdir = Path(workdir)
        self.timeout = timeout
        self._clock = clock

    def command(self, prompt_file: str, model: str, output_format: str = "json") -> list[str]:
        # A ".py" binary is the fake CLI of the test suite.
        prefix = [sys.executable, "-S"] if self.claude_bin.endswith(".py") else []
        cmd = prefix + [
            self.claude_bin, "-p", "--safe-mode", "--settings", json.dumps(CLI_SETTINGS),
            "--tools", "", "--strict-mcp-config", "--setting-sources", "",
            "--disable-slash-commands", "--no-session-persistence",
            "--system-prompt-file", prompt_file, "--output-format", output_format,
            "--effort", "low", "--model", model,
        ]
        return cmd + ["--verbose"] if output_format == "stream-json" else cmd

    async def _run(self, system: str, user: str, model: str, output_format: str) -> tuple[int, str, str]:
        self.workdir.mkdir(parents=True, exist_ok=True)
        fd, prompt_file = tempfile.mkstemp(prefix="system-", suffix=".txt", dir=self.workdir)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(system)
            if os.name == "nt":
                extra: dict[str, Any] = {
                    "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                }
            else:
                extra = {"start_new_session": True}
            try:
                proc = await asyncio.create_subprocess_exec(
                    *self.command(prompt_file, model, output_format),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE, cwd=self.workdir,
                    env=child_env(os.environ, self._token), **extra,
                )
            except OSError as exc:
                raise LLMError(f"cannot start Claude CLI ({type(exc).__name__}); check CLAUDE_BIN") from None
            try:
                out, err = await asyncio.wait_for(proc.communicate(user.encode("utf-8")), self.timeout)
            except asyncio.TimeoutError:
                _kill_tree(proc)
                await proc.wait()
                raise LLMTimeout(f"Claude did not answer within {self.timeout:g} seconds") from None
            except asyncio.CancelledError:
                _kill_tree(proc)
                raise

            def clean(raw: bytes) -> str:
                return raw.decode("utf-8", errors="replace").replace(self._token, REDACTED)

            return proc.returncode or 0, clean(out), clean(err)
        finally:
            Path(prompt_file).unlink(missing_ok=True)

    def _parse(self, code: int, out: str, err: str) -> Completion:
        data: Any = None
        for line in reversed(out.splitlines()):
            if line.strip():
                try:
                    data = json.loads(line)
                except ValueError:
                    pass
                break
        if not isinstance(data, dict):
            raise classify(err or out or f"exit code {code}", None, self._clock())
        text = data.get("result") if isinstance(data.get("result"), str) else ""
        if data.get("is_error") or data.get("subtype") != "success":
            status = data.get("api_error_status")
            raise classify(f"{text} {err}".strip() or f"exit code {code}",
                           status if isinstance(status, int) else None, self._clock())
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        tokens_in = sum(
            int(usage.get(key) or 0)
            for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
        )
        return Completion(text, tokens_in, int(usage.get("output_tokens") or 0))

    async def complete(self, system: str, user: str, model: str) -> Completion:
        return self._parse(*await self._run(system, user, model, "json"))

    async def inspect(self, model: str) -> tuple[dict[str, Any], Completion]:
        """One tiny request that also reports what the CLI has loaded."""
        code, out, err = await self._run("Reply with exactly: OK", "ping", model, "stream-json")
        init: dict[str, Any] = {}
        result_line = ""
        for line in out.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            if event.get("type") == "system" and event.get("subtype") == "init":
                init = {k: event.get(k) for k in ("tools", "mcp_servers", "plugins", "skills", "apiKeySource", "model")}
            elif event.get("type") == "result":
                result_line = line
        return init, self._parse(code, result_line or out, err)


class ClaudeLLM:
    """Budget, limit pause, retry and usage accounting around ``ClaudeCLI``.

    ``notify(kind, dedupe_key, text)`` tells the owner about a pause (once per pause).
    """

    def __init__(
        self, settings: Settings, db: Database, cli: ClaudeCLI, *,
        clock: Callable[[], datetime] = utcnow,
        notify: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.cli = cli
        self.clock = clock
        self.notify = notify or (lambda kind, key, text: None)
        self._lock = asyncio.Lock()
        self._file_lock = FileLock(settings.data_dir / "claude.lock")

    # --- state -------------------------------------------------------------

    def _day_start(self) -> datetime:
        local = self.clock().astimezone(self.settings.tz)
        return datetime.combine(local.date(), time(), self.settings.tz)

    def calls_today(self, purpose: Optional[str] = None) -> int:
        query = select(func.count()).select_from(LlmUsage).where(LlmUsage.created_at >= self._day_start())
        if purpose:
            query = query.where(LlmUsage.purpose == purpose)
        with self.db.session() as session:
            return session.scalar(query) or 0

    def blocked_until(self) -> Optional[datetime]:
        with self.db.session() as session:
            until = get_time_state(session, "llm_blocked_until")
        return until if until and until > self.clock() else None

    def calls_left(self, purpose: str) -> int:
        left = self.settings.max_llm_calls - self.calls_today()
        # One call per day stays reserved for the daily report until it has been used.
        if purpose != PURPOSE_DAILY and self.settings.daily_report and not self.calls_today(PURPOSE_DAILY):
            left -= 1
        return max(left, 0)

    def ensure_available(self, purpose: str) -> None:
        until = self.blocked_until()
        if until:
            raise LLMLimitError("Claude is paused until the subscription limit resets", until)
        if self.calls_left(purpose) <= 0:
            day = self._day_start().date().isoformat()
            self.notify(
                "llm_budget", f"llm_budget:{day}",
                f"⏳ Bugungi Claude chaqiruvlari chegarasiga yetildi ({self.settings.max_llm_calls} ta). "
                "Qolgan postlar navbatda, ertaga davom etadi.",
            )
            raise LLMBudgetExceeded("the daily Claude call budget is used up")

    def _pause(self, error: LLMLimitError) -> None:
        now = self.clock()
        until = error.resets_at or now + LIMIT_COOLDOWN
        with self.db.session() as session:
            set_state(session, "llm_blocked_until", until.isoformat())
            since = get_state(session, "llm_limited_since")
            if since is None:
                since = now.isoformat()
                set_state(session, "llm_limited_since", since)
        # Same key for repeated pauses of one limit episode, so the owner hears once.
        self.notify(
            "llm_limit", f"llm_limit:{since}",
            "⏸ Claude obunasi limiti tugadi. Taxminan "
            f"{until.astimezone(self.settings.tz):%d.%m %H:%M} gacha Claude chaqirilmaydi. "
            "Postlar yig'ilishda davom etadi va navbatda saqlanadi.",
        )

    def record(self, purpose: str, model: str, completion: Optional[Completion]) -> None:
        with self.db.session() as session:
            session.add(LlmUsage(
                purpose=purpose, model=model, ok=completion is not None, created_at=self.clock(),
                input_tokens=completion.input_tokens if completion else 0,
                output_tokens=completion.output_tokens if completion else 0,
            ))
            if completion:
                set_state(session, "llm_limited_since", None)
                set_state(session, "llm_blocked_until", None)

    # --- calls ---------------------------------------------------------------

    async def _call(self, system: str, user: str, model: str, purpose: str) -> Completion:
        completion: Optional[Completion] = None
        try:
            completion = await self.cli.complete(system, user, model)
            return completion
        except LLMLimitError as exc:
            self._pause(exc)
            raise
        finally:
            self.record(purpose, model, completion)

    async def _acquire_file_lock(self) -> None:
        deadline = asyncio.get_running_loop().time() + self.cli.timeout + 30
        while not self._file_lock.acquire():
            if asyncio.get_running_loop().time() > deadline:
                raise LLMUnavailable("another process is using Claude")
            await asyncio.sleep(0.5)

    async def complete_json(
        self, system: str, user: str, model: str, *, purpose: str, validate: Callable[[Any], T]
    ) -> T:
        async with self._lock:
            await self._acquire_file_lock()
            try:
                for attempt in (1, 2):
                    self.ensure_available(purpose)
                    completion = await self._call(system, user, model, purpose)
                    try:
                        return validate(parse_json_reply(completion.text))
                    except (ValueError, TypeError, KeyError, AttributeError) as exc:
                        # Our own messages and JSON positions only, never the reply text.
                        log.warning("Invalid Claude output for %s (attempt %d): %s", purpose, attempt, str(exc)[:200])
                raise LLMInvalidOutput(f"Claude returned invalid JSON twice for {purpose}")
            finally:
                self._file_lock.release()
