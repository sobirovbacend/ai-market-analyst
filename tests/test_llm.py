"""ClaudeLLM and ClaudeCLI against a fake ``claude`` program."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from analyst.db import Alert, LlmUsage
from analyst.llm import (
    ClaudeCLI, ClaudeLLM, LLMAuthError, LLMBudgetExceeded, LLMInvalidOutput, LLMLimitError, LLMTimeout, child_env,
    parse_reset,
)

from .conftest import BOT_TOKEN, NOW, OAUTH

FAKE = r'''
import json, os, subprocess, sys, time
here = os.path.dirname(os.path.abspath(__file__))
argv, stdin = sys.argv[1:], sys.stdin.buffer.read().decode("utf-8")
prompt = argv[argv.index("--system-prompt-file") + 1]
modes = open(os.path.join(here, "modes")).read().split()
log = os.path.join(here, "calls")
number = len(os.listdir(log))
mode = modes[min(number, len(modes) - 1)]
record = {"argv": argv, "stdin": stdin, "env": dict(os.environ), "system": open(prompt, encoding="utf-8").read(), "prompt": prompt}
if mode == "sleep":
    record["child"] = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]).pid
with open(os.path.join(log, f"{number:03}.json"), "w", encoding="utf-8") as f:
    json.dump(record, f)
def out(text, error=False):
    print(json.dumps({"type": "result", "subtype": "success", "is_error": error, "result": text,
                      "usage": {"input_tokens": 10, "cache_read_input_tokens": 5, "output_tokens": 7}}))
if "stream-json" in argv:
    print(json.dumps({"type": "system", "subtype": "init", "tools": [], "mcp_servers": [], "plugins": [], "skills": [], "apiKeySource": "none", "model": "fake"}))
if mode == "ok": out('{"a": 1}')
elif mode == "fence": out('```json\n{"a": 1}\n```')
elif mode == "broken": out('{"a": ')
elif mode == "limit": out("Claude AI usage limit reached|%d" % EPOCH, True); sys.exit(1)
elif mode == "limit_plain": out("You've hit your limit", True); sys.exit(1)
elif mode == "auth": sys.stderr.write("Invalid API key. Please run /login " + os.environ["CLAUDE_CODE_OAUTH_TOKEN"]); sys.exit(1)
elif mode == "sleep": time.sleep(60)
'''
RESET = NOW + timedelta(hours=3)


class Fake:
    def __init__(self, world, tmp_path, timeout=30.0):
        self.dir = tmp_path / "fake"
        (self.dir / "calls").mkdir(parents=True)
        self.bin = self.dir / "claude.py"
        self.bin.write_text(FAKE.replace("EPOCH", str(int(RESET.timestamp()))), encoding="utf-8")
        self.world, self.timeout = world, timeout
        self.restart()

    def restart(self):
        cli = ClaudeCLI(str(self.bin), OAUTH, self.dir / "run", timeout=self.timeout, clock=self.world.clock)
        self.llm = ClaudeLLM(self.world.settings, self.world.db, cli, clock=self.world.clock, notify=self.world.health.notice)

    def modes(self, *modes):
        (self.dir / "modes").write_text(" ".join(modes))

    def calls(self):
        return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((self.dir / "calls").iterdir())]

    async def ask(self, purpose="extract", user="salom"):
        return await self.llm.complete_json("tizim", user, "haiku", purpose=purpose, validate=lambda d: d["a"])


@pytest.fixture
def fake(world, tmp_path):
    return Fake(world, tmp_path)


async def test_post_text_only_through_stdin_and_clean_env(fake, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "BOT_TOKEN", "TELEGRAM_API_HASH", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
                 "CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_USE_BEDROCK"):
        monkeypatch.setenv(name, "leak")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "parent-token")
    fake.modes("ok")
    assert await fake.ask(user="Маҳсулот нархи 🔥 990 000 сум") == 1
    call = fake.calls()[0]
    assert call["stdin"] == "Маҳсулот нархи 🔥 990 000 сум"
    assert "990 000" not in " ".join(call["argv"]) and OAUTH not in " ".join(call["argv"])
    env = {key.upper(): value for key, value in call["env"].items()}
    assert "leak" not in env.values() and BOT_TOKEN not in env.values()
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == OAUTH
    assert call["system"] == "tizim" and not os.path.exists(call["prompt"])
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == "" and argv[argv.index("--setting-sources") + 1] == ""
    for flag in ("--safe-mode", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence"):
        assert flag in argv
    assert "--bare" not in argv
    assert json.loads(argv[argv.index("--settings") + 1])["disableAllHooks"] is True


def test_child_env_drops_every_listed_variable():
    base = {"ANTHROPIC_API_KEY": "x", "anthropic_base_url": "x", "TELEGRAM_API_ID": "x", "PATH": "p"}
    env = child_env(base, OAUTH)
    assert env["PATH"] == "p" and "x" not in env.values()


async def test_usage_is_recorded_and_fence_accepted(fake):
    fake.modes("fence")
    assert await fake.ask() == 1
    with fake.world.db.session() as session:
        row = session.scalars(select(LlmUsage)).one()
    assert (row.purpose, row.input_tokens, row.output_tokens, row.ok) == ("extract", 15, 7, True)


async def test_broken_json_is_retried_once(fake):
    fake.modes("broken", "ok")
    assert await fake.ask() == 1
    fake.modes("broken")
    with pytest.raises(LLMInvalidOutput):
        await fake.ask()
    assert len(fake.calls()) == 4


async def test_limit_pauses_until_reset_and_survives_restart(fake):
    fake.modes("limit", "ok")
    with pytest.raises(LLMLimitError):
        await fake.ask()
    assert fake.llm.blocked_until() == RESET
    fake.restart()
    with pytest.raises(LLMLimitError):
        await fake.ask()
    assert len(fake.calls()) == 1  # nothing was started while paused
    fake.world.clock.advance(hours=3, minutes=1)
    assert await fake.ask() == 1


async def test_limit_without_time_pauses_an_hour_and_notifies_once(fake):
    fake.modes("limit_plain")
    for _ in range(3):
        with pytest.raises(LLMLimitError):
            await fake.ask()
        assert fake.llm.blocked_until() == fake.world.clock() + timedelta(minutes=60)
        fake.world.clock.advance(minutes=61)
    with fake.world.db.session() as session:
        assert len(session.scalars(select(Alert).where(Alert.kind == "llm_limit")).all()) == 1


async def test_daily_budget_keeps_one_call_for_the_daily_report(world, tmp_path, make_world):
    small = make_world(MAX_LLM_CALLS_PER_DAY="3")
    fake = Fake(small, tmp_path)
    fake.modes("ok")
    await fake.ask()
    await fake.ask()
    for _ in range(2):
        with pytest.raises(LLMBudgetExceeded):
            await fake.ask()
    fake.restart()
    with pytest.raises(LLMBudgetExceeded):
        await fake.ask("report_weekly")
    assert await fake.ask("report_daily") == 1
    with pytest.raises(LLMBudgetExceeded):
        await fake.ask("report_daily")
    assert len(fake.calls()) == 3
    with small.db.session() as session:
        assert len(session.scalars(select(Alert).where(Alert.kind == "llm_budget")).all()) == 1
    small.clock.advance(days=1)
    assert await fake.ask() == 1


async def test_auth_error_hides_the_token(fake):
    fake.modes("auth")
    with pytest.raises(LLMAuthError) as error:
        await fake.ask()
    assert OAUTH not in str(error.value) and "[REDACTED]" in str(error.value)


def _alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout
        return str(pid).encode() in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    with open(f"/proc/{pid}/stat") as handle:
        return handle.read().split()[2] != "Z"


async def test_timeout_kills_the_whole_process_tree(world, tmp_path):
    fake = Fake(world, tmp_path, timeout=4)
    fake.modes("sleep")
    with pytest.raises(LLMTimeout):
        await fake.ask()
    child = fake.calls()[0]["child"]
    deadline = time.time() + 5
    while _alive(child) and time.time() < deadline:
        time.sleep(0.2)
    assert not _alive(child)


async def test_only_one_process_at_a_time(fake):
    fake.modes("ok")
    running = peak = 0
    original = fake.llm.cli.complete

    async def tracked(*args):
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        try:
            return await original(*args)
        finally:
            running -= 1

    fake.llm.cli.complete = tracked
    await asyncio.gather(*(fake.ask() for _ in range(3)))
    assert peak == 1


def test_parse_reset_texts():
    assert parse_reset("resets 3pm (Asia/Tashkent)", NOW) == datetime(2026, 3, 10, 10, 0, tzinfo=timezone.utc)
    assert parse_reset("resets 2am (Asia/Tashkent)", NOW) == datetime(2026, 3, 10, 21, 0, tzinfo=timezone.utc)
    assert parse_reset("resets Mar 12, 3pm (UTC)", NOW) == datetime(2026, 3, 12, 15, 0, tzinfo=timezone.utc)
    assert parse_reset("limit reached|1000000000", NOW) is None  # already in the past


async def test_inspect_reports_isolation(fake):
    fake.modes("ok")
    init, completion = await fake.llm.cli.inspect("haiku")
    assert init["tools"] == [] and init["plugins"] == [] and completion.text


def test_only_installed_plugins_are_a_problem():
    from analyst.llm import added_plugins

    shipped = {"name": "cc-plugin-new", "path": "builtin", "source": "cc-plugin-new@builtin"}
    installed = {"name": "x", "path": "C:/plugins/x", "source": "x@market"}
    assert added_plugins([shipped, installed]) == [installed] and added_plugins(None) == []
