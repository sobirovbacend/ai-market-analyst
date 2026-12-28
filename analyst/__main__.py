"""Command line: python -m analyst <command>."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from pathlib import Path
from typing import Any, Optional

from .config import ConfigError, Settings, load_settings
from .db import Database, utcnow
from .health import Health, setup_logging
from .llm import ClaudeCLI, ClaudeLLM, LLMError, added_plugins
from .lock import FileLock

log = logging.getLogger(__name__)
EXIT_FAILED, EXIT_CONFIG = 1, 2


def open_database(settings: Settings) -> Database:
    """Create or upgrade the database and apply the current accuracy rules to stored prices."""
    from .detect import retract_wrong_alerts
    from .quality import refresh

    db = Database(settings.database_url)
    db.create_all()
    changed = refresh(db, settings)
    with db.session() as session:
        retracted = retract_wrong_alerts(session)
    if retracted:
        log.info("%d wrong price alerts withdrawn", retracted)
    if changed:
        log.info("Accuracy rules applied to %d stored offers", changed)
    return db


def build(settings: Settings) -> tuple[Any, ClaudeCLI]:
    """Wire the whole application together."""
    from .collectors.telegram import ReadOnlyTelegram, TelegramCollector
    from .rates import fetch_rate
    from .service import Service

    db = open_database(settings)
    health = Health(db, settings)
    cli = ClaudeCLI(settings.claude_bin, settings.oauth_token, settings.data_dir / "claude-run")
    llm = ClaudeLLM(settings, db, cli, notify=health.notice)
    api = ReadOnlyTelegram(settings.session_path, settings.api_id, settings.api_hash)
    return Service(db, settings, TelegramCollector(api), llm, health, fetch_rate=fetch_rate), cli


def run_lock(settings: Settings) -> FileLock:
    """Held by whatever process uses the Telethon session."""
    return FileLock(settings.data_dir / "run.lock")


async def run(settings: Settings) -> int:
    """The website, the bot and the schedule in one process."""
    from .web.server import WebServer

    service, _ = build(settings)
    web = None
    if settings.web_port:
        web = WebServer(service.db, settings, service)
        try:
            web.start()
        except OSError:  # the bot is still useful without the website
            log.error("Website is off: port %s is already in use", settings.web_port)
            web = None
    try:
        return await run_bot(settings, service)
    finally:
        if web:
            await web.stop()
        service.db.dispose()


async def serve_web(settings: Settings) -> int:
    """Only the website, e.g. to look at the data while the bot is off."""
    from .rates import update_rates
    from .web.server import WebServer

    if not settings.web_port:
        print("The website is off (WEB_PORT=off in .env).", file=sys.stderr)
        return EXIT_CONFIG
    db = open_database(settings)
    web = WebServer(db, settings)
    try:
        web.start()
    except OSError:
        print(f"Port {settings.web_port} is already in use. The website may already be running: {web.url}",
              file=sys.stderr)
        db.dispose()
        return EXIT_FAILED
    try:
        try:  # only the official exchange rates come from the internet in this mode
            await update_rates(db, settings, utcnow())
        except Exception:
            log.exception("Exchange rates failed")
        await web.wait()
    finally:
        await web.stop()
        db.dispose()
    return 0


def set_password_command(settings: Settings, args: argparse.Namespace) -> int:
    """Interactive, run by a human. The password is never shown or logged."""
    from getpass import getpass

    from .web.auth import AuthError, set_password

    db = open_database(settings)
    try:
        first = getpass("Yangi parol (yozganda ko'rinmaydi): ")
        if getpass("Parolni takrorlang: ") != first:
            print("Parollar bir xil emas. Qaytadan urinib ko'ring.", file=sys.stderr)
            return EXIT_FAILED
        name = set_password(db, args.user, first, utcnow())
    except AuthError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_FAILED
    except EOFError:
        print("Bu buyruqni terminalda o'zingiz ishga tushiring.", file=sys.stderr)
        return EXIT_FAILED
    finally:
        db.dispose()
    print(f"Tayyor. Login: {name}. Avval ochilgan sessiyalar yopildi.")
    return 0


async def run_bot(settings: Settings, service: Any) -> int:
    from .bot import Sender, build_dispatcher, make_bot, send_matches, set_commands
    from .scheduler import build_scheduler, catch_up

    bot = make_bot(settings.bot_token)
    sender = Sender(bot, settings.owner_id)

    async def deliver() -> None:
        try:
            await service.deliver(sender.text, sender.photo)
        except Exception as exc:
            log.error("Delivery failed: %s", type(exc).__name__)

    async def propose() -> None:
        """Ask the owner about a few new product matches after each check."""
        try:
            await send_matches(service, sender, only_new=True)
        except Exception as exc:
            log.error("Match proposals failed: %s", type(exc).__name__)

    async def start_up() -> None:
        try:
            await catch_up(service, deliver, propose)
        except Exception as exc:
            log.exception("Catch-up failed")
            service.health.error("scheduler", type(exc).__name__)

    scheduler = build_scheduler(service, deliver, propose)
    dispatcher = build_dispatcher(service, sender)
    # Offline at log-on is normal on a laptop: wait for the network instead of exiting.
    while True:
        try:
            await set_commands(bot)
            break
        except Exception as exc:
            if type(exc).__name__ == "TelegramUnauthorizedError":
                log.error("BOT_TOKEN was rejected by Telegram")
                await bot.session.close()
                return EXIT_CONFIG
            log.warning("Telegram is not reachable yet (%s), retrying", type(exc).__name__)
            await asyncio.sleep(15)
    scheduler.start()
    task = asyncio.create_task(start_up())
    log.info("Started")
    try:
        await dispatcher.start_polling(bot, allowed_updates=["message", "callback_query"])
    finally:
        scheduler.shutdown(wait=False)
        task.cancel()
        await service.collector.close()
        await bot.session.close()
    return 0


async def check(settings: Settings) -> int:
    """Session, bot token, Claude CLI and database. Prints JSON without secrets."""
    from sqlalchemy import text

    from .bot import make_bot
    from .collectors.telegram import ReadOnlyTelegram

    report: dict[str, Any] = {}

    def failed(exc: BaseException) -> dict[str, Any]:
        return {"ok": False, "error": settings.redact(f"{type(exc).__name__}: {exc}")[:400]}

    db = Database(settings.database_url)
    try:
        db.create_all()
        with db.session() as session:
            session.execute(text("SELECT 1"))
        report["database"] = {"ok": True, "backend": db.engine.dialect.name}
    except Exception as exc:
        report["database"] = failed(exc)

    lock = run_lock(settings)
    if lock.acquire():
        api = ReadOnlyTelegram(settings.session_path, settings.api_id, settings.api_hash)
        try:
            await asyncio.wait_for(api.connect(), 60)
            report["telegram_session"] = {"ok": True}
        except Exception as exc:
            report["telegram_session"] = failed(exc) | {"hint": "run: python -m analyst login"}
        finally:
            await api.disconnect()
            lock.release()
    else:
        report["telegram_session"] = {"ok": True, "note": "in use by the running bot, not tested"}

    bot = make_bot(settings.bot_token)
    try:
        me = await bot.get_me()
        report["bot"] = {"ok": True, "username": me.username}
    except Exception as exc:
        report["bot"] = failed(exc)
    finally:
        await bot.session.close()

    cli = ClaudeCLI(settings.claude_bin, settings.oauth_token, settings.data_dir / "claude-run")
    completion = None
    try:
        init, completion = await cli.inspect(settings.model_extract)
        isolated = {name: init.get(name) or [] for name in ("tools", "mcp_servers", "plugins", "skills")}
        isolated["plugins"] = added_plugins(isolated["plugins"])
        problems = [f"{name} is not empty" for name, value in isolated.items() if value]
        if not init:
            problems.append("no init event from the CLI")
        if init.get("apiKeySource") not in (None, "none"):
            problems.append("an API key is used instead of the subscription token; "
                            "run `claude auth logout`, then check again")
        report["claude"] = {"ok": not problems, "model": init.get("model"), **isolated,
                            "api_key_source": init.get("apiKeySource"), "reply": completion.text[:50]}
        if problems:
            report["claude"]["error"] = "; ".join(problems)
    except LLMError as exc:
        report["claude"] = failed(exc)
    if report["database"]["ok"]:
        ClaudeLLM(settings, db, cli).record("check", settings.model_extract, completion)
    db.dispose()
    report["ok"] = all(part["ok"] for part in report.values())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else EXIT_FAILED


async def backfill(settings: Settings, args: argparse.Namespace) -> int:
    from .service import AddError

    service, _ = build(settings)
    try:
        source, added = await service.add_channel(args.handle, args.name or "", own=args.own, days=args.days)
    except AddError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    finally:
        await service.collector.close()
    print(f"@{source.handle}: {added} new posts")
    return 0


async def photo_trial(settings: Settings, args: argparse.Namespace) -> int:
    from .similar import Embedder, ModelError, ensure_model, photo_trial as compare, trial_settings

    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"Folder not found: {folder}", file=sys.stderr)
        return EXIT_FAILED
    try:
        embed = Embedder(await asyncio.to_thread(ensure_model, settings))
    except ModelError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    service, _ = build(trial_settings(settings, args.days))
    try:
        page = await compare(service, embed, folder, args.channels, days=args.days, photos=args.photos)
    finally:
        await service.collector.close()
    if page is None:
        return EXIT_FAILED
    print(f"Tayyor. Natijani brauzerda oching: {page}")
    return 0


async def extract(settings: Settings, args: argparse.Namespace) -> int:
    from sqlalchemy import select
    from sqlalchemy.orm import joinedload

    from .db import Offer
    from .normalize import format_money

    service, _ = build(settings)
    try:
        result = await service.extractor.run(args.limit)
    except LLMError as exc:
        print(f"Error: {settings.redact(str(exc))}", file=sys.stderr)
        return EXIT_FAILED
    print(f"posts: {result.processed}, offers: {result.offers}, failed: {result.failed}, "
          f"Claude calls today: {service.llm.calls_today()}")
    if args.show:
        with service.db.session() as session:
            query = select(Offer).options(joinedload(Offer.post)).order_by(Offer.id.desc()).limit(args.limit)
            print("| Post | Product | Price | Confidence | Verified | Link |\n|---|---|---|---|---|---|")
            for offer in session.scalars(query):
                price = format_money(offer.price, offer.currency) if offer.price else "-"
                cells = [" ".join(offer.post.text.split())[:70], offer.name_raw, price,
                         f"{offer.confidence:.2f}", "yes" if offer.verified else "NO", offer.post.url]
                print("| " + " | ".join(cell.replace("|", "/") for cell in cells) + " |")
    return 0


async def report(settings: Settings, args: argparse.Namespace) -> int:
    from html import unescape

    service, _ = build(settings)
    created = await service.report(args.kind)
    charts = service.charts(created)
    if args.print:
        print(unescape(re.sub(r"</?(?:b|i)>", "", created.text)))
    folder = settings.data_dir / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    for index, (caption, image) in enumerate(charts, 1):
        path = folder / f"{args.kind}-{created.id}-{index}.png"
        path.write_bytes(image)
        print(f"[chart] {caption}: {path}")
    if not args.print:
        print(f"Report {created.id} saved")
    return 0


def import_file(settings: Settings, args: argparse.Namespace) -> int:
    from .products import ImportFailed, import_products

    path = Path(args.file)
    if not path.is_file():
        print(f"File not found: {path}", file=sys.stderr)
        return EXIT_FAILED
    db = open_database(settings)
    try:
        with db.session() as session:
            result = import_products(session, path.name, path.read_bytes(), utcnow())
    except ImportFailed as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_FAILED
    print(f"added: {result.added}, updated: {result.updated}, skipped: {len(result.skipped)}")
    for line in result.skipped:
        print(f"  {line}")
    return 0


def parser() -> argparse.ArgumentParser:
    main_parser = argparse.ArgumentParser(prog="python -m analyst")
    main_parser.add_argument("--log-file", type=Path, help="log file (default: data/analyst.log)")
    # Accepted after the subcommand too: `run --log-file data/analyst.log`.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--log-file", type=Path, default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    commands = main_parser.add_subparsers(dest="command", required=True)

    def add(name: str, text: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, help=text, parents=[common])

    def positive(raw: str) -> int:
        value = int(raw)
        if value < 1:
            raise argparse.ArgumentTypeError("must be at least 1")
        return value

    add("run", "start the website, the bot, the collector and the schedule")
    add("web", "start only the website")
    item = add("set-password", "set the website password (interactive, run by a human)")
    item.add_argument("--user", default="admin", help="login name (default: admin)")
    add("login", "create the Telethon session (interactive, run by a human)")
    add("check", "check the session, bot token, Claude CLI and database")
    item = add("backfill", "collect the history of one channel")
    item.add_argument("handle")
    item.add_argument("--days", type=positive)
    item.add_argument("--name", help="competitor name for a new channel")
    item.add_argument("--own", action="store_true", help="this is our own channel")
    item = add("photo-trial", "find our garments in the photos of public channels (separate database, no Claude calls)")
    item.add_argument("folder", help="one subfolder with photos per garment")
    item.add_argument("channels", nargs="+")
    item.add_argument("--days", type=positive, default=14)
    item.add_argument("--photos", type=positive, default=300, help="how many photos to download at most")
    item = add("extract", "extract products from queued posts")
    item.add_argument("--limit", type=positive, default=20)
    item.add_argument("--show", action="store_true", help="print the newest offers as a table")
    item = add("report", "create a report without sending it")
    item.add_argument("kind", choices=("daily", "weekly", "monthly"))
    item.add_argument("--print", action="store_true")
    item = add("import-products", "load our products from Excel or CSV")
    item.add_argument("file")
    return main_parser


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):  # Uzbek text on a cp1251/cp866 console
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args(argv)
    try:
        settings = load_settings()
    except ConfigError as exc:
        message = f"Configuration error: {exc}"
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        elif args.log_file:  # pythonw.exe has no console
            args.log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(args.log_file, "a", encoding="utf-8") as handle:
                handle.write(message + "\n")
        return EXIT_CONFIG
    setup_logging(settings, args.log_file)

    if args.command == "check":
        return asyncio.run(check(settings))
    if args.command == "extract":
        return asyncio.run(extract(settings, args))
    if args.command == "report":
        return asyncio.run(report(settings, args))
    if args.command == "import-products":
        return import_file(settings, args)

    if args.command == "set-password":
        return set_password_command(settings, args)
    if args.command == "web":
        try:
            return asyncio.run(serve_web(settings))
        except KeyboardInterrupt:
            return 0

    # These use the Telethon session, which only one process may open.
    lock = run_lock(settings)
    if not lock.acquire():
        print("The bot is already running. Stop it first.", file=sys.stderr or sys.__stdout__)
        return EXIT_FAILED
    try:
        if args.command == "login":
            from .collectors.telegram import login

            name = login(settings.session_path, settings.api_id, settings.api_hash)
            print(f"Tayyor, {name}. Sessiya saqlandi.")
            return 0
        if args.command == "backfill":
            return asyncio.run(backfill(settings, args))
        if args.command == "photo-trial":
            return asyncio.run(photo_trial(settings, args))
        return asyncio.run(run(settings))
    except KeyboardInterrupt:
        return 0
    finally:
        lock.release()


if __name__ == "__main__":
    sys.exit(main())
