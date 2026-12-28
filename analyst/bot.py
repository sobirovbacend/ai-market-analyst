"""The control bot (aiogram). Only the owner can use it; all texts are Uzbek."""

from __future__ import annotations

import asyncio
import html
import io
import logging
from typing import Any, Awaitable, Callable, Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BotCommand, BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions,
    Message, TelegramObject,
)
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from .alerts import alerts_enabled, set_alerts_enabled, split_message
from .db import Competitor, ErrorEvent, Offer, OwnProduct, Post, ProductMatch, Source, get_time_state
from .attributes import CONDITION_NAMES
from .detect import detect_cheaper_now, esc, format_percent, latest_offers
from .extract import queue_size
from .llm import PURPOSE_DAILY
from .matching import decide_match, pending_matches
from .normalize import GENERAL_KEY, format_money
from .products import ImportFailed, import_products, search
from .quality import compare, is_stale, matched_own, percent_change, usable_offers
from .rates import Rates
from .reports import KINDS, TITLES, comparison
from .service import AddError, Service

log = logging.getLogger(__name__)
CLOSED_TEXT = "Bu yopiq bot."
MAX_UPLOAD = 5 * 1024 * 1024
PRODUCTS_SHOWN = 100

HELP = """\
<b>Raqobatchilar monitoringi</b>

Ochiq Telegram kanallarini kuzataman: narxlar, yangi mahsulotlar va aksiyalar.

<b>Kanallar</b>
/add havola nomi — raqobatchi kanalini qo'shish
   masalan: /add https://t.me/kanal Raqobatchi X
/add_own havola — o'z kanalimizni qo'shish
/channels — kanallar ro'yxati va o'chirish

<b>Mahsulotlarimiz</b>
Excel (.xlsx) yoki CSV faylni shu chatga yuboring. Ustunlar: nomi, kategoriya, narx, valyuta, xotira, holat, rang, tannarx, havola
/products — ro'yxat
/matches — mosliklarni tasdiqlash

<b>Narxlar</b>
/price mahsulot — hamma raqobatchidagi oxirgi narx
/compare — qayerda qimmat yoki arzonmiz

<b>Hisobotlar</b>
/report daily, /report weekly, /report monthly

<b>Tizim</b>
/alerts — ogohlantirishlarni yoqish yoki o'chirish
/status — tizim holati"""

COMMANDS = [
    ("add", "Raqobatchi kanalini qo'shish"), ("add_own", "O'z kanalimizni qo'shish"),
    ("channels", "Kanallar ro'yxati"), ("products", "Mahsulotlarimiz"), ("price", "Mahsulot narxini topish"),
    ("compare", "Narxlarni solishtirish"), ("matches", "Mosliklarni tasdiqlash"),
    ("report", "Hisobot: daily, weekly, monthly"), ("alerts", "Ogohlantirishlar"), ("status", "Tizim holati"),
    ("help", "Qo'llanma"),
]


class OwnerOnly:
    """Outer middleware: nobody but the owner reaches any handler."""

    def __init__(self, owner_id: int) -> None:
        self.owner_id = owner_id

    async def __call__(
        self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]], event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        user = getattr(event, "from_user", None)
        chat = event.message.chat if isinstance(event, CallbackQuery) and event.message else getattr(event, "chat", None)
        private = chat is None or chat.type == "private"
        if user is not None and user.id == self.owner_id and private:
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            await event.answer(CLOSED_TEXT)
        elif isinstance(event, Message) and private:
            await event.answer(CLOSED_TEXT)
        return None


class Sender:
    """Sends to the owner only."""

    def __init__(self, bot: Bot, owner_id: int) -> None:
        self.bot = bot
        self.owner_id = owner_id

    async def text(self, text: str, markup: Optional[InlineKeyboardMarkup] = None) -> None:
        parts = split_message(text)
        for index, part in enumerate(parts):
            await self.bot.send_message(
                self.owner_id, part, reply_markup=markup if index == len(parts) - 1 else None)

    async def photo(self, image: bytes, caption: str) -> None:
        await self.bot.send_photo(
            self.owner_id, BufferedInputFile(image, "chart.png"), caption=html.escape(caption, quote=False))


def _match_message(match: ProductMatch, name: str) -> tuple[str, InlineKeyboardMarkup]:
    text = (f"🤖 Taxminiy moslik ({match.confidence * 100:.0f}%)\n\n"
            f"Bizda: <b>{esc(match.own_product.name)}</b>\nRaqobatchida: <b>{esc(name)}</b>\n\nBu bir xil mahsulotmi?")
    return text, InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="✅ Ha, bir xil", callback_data=f"match:{match.id}:yes"),
        InlineKeyboardButton(text="❌ Yo'q", callback_data=f"match:{match.id}:no"),
    ]])


async def send_matches(service: Service, sender: Sender, *, only_new: bool = False, limit: int = 5) -> int:
    messages = []
    with service.db.session() as session:
        for match in pending_matches(session, limit, only_new=only_new):
            name = session.scalar(
                select(Offer.name_raw).where(Offer.product_key == match.competitor_product_key)
                .order_by(Offer.id.desc()).limit(1)) or match.competitor_product_key
            messages.append(_match_message(match, name))
            match.asked_at = service.clock()
    for text, markup in messages:
        await sender.text(text, markup)
    return len(messages)


def build_router(service: Service, sender: Sender) -> Router:
    router = Router()
    settings = service.settings
    tasks: set[asyncio.Task] = set()

    def local(when: Any) -> str:
        return f"{when.astimezone(settings.tz):%d.%m %H:%M}" if when else "hali yo'q"

    def background(work: Awaitable[None]) -> None:
        """Long work must not block other commands."""
        async def guarded() -> None:
            try:
                await work
            except Exception as exc:
                log.exception("Background command failed")
                service.health.error("bot", type(exc).__name__)

        task = asyncio.create_task(guarded())
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    @router.message(CommandStart())
    @router.message(Command("help"))
    async def help_command(message: Message) -> None:
        await sender.text(HELP)

    async def add(link: str, name: str, own: bool) -> None:
        try:
            source, added = await service.add_channel(link, name, own=own)
        except AddError as exc:
            await sender.text(f"❌ {esc(str(exc))}")
            return
        with service.db.session() as session:
            queued = queue_size(session)
        text = f"✅ @{source.handle} qo'shildi. {settings.backfill_days} kunlik tarixdan {added} ta post yig'ildi."
        if queued:
            text += f"\nNavbatda {queued} ta post, mahsulot va narxlar ajratilmoqda..."
        await sender.text(text)
        if queued:
            result = await service.extract()
            with service.db.session() as session:
                left = queue_size(session)
            text = f"Tayyor: {result.processed} ta postdan {result.offers} ta mahsulot ajratildi."
            if left:
                text += f" {left} ta post navbatda qoldi, keyinroq davom etadi."
            await sender.text(text)
        await service.match()
        await send_matches(service, sender, only_new=True)

    @router.message(Command("add"))
    async def add_command(message: Message, command: CommandObject) -> None:
        parts = (command.args or "").split(maxsplit=1)
        if len(parts) < 2:
            await sender.text("Yozilishi: /add https://t.me/kanal Raqobatchi nomi")
            return
        await sender.text("⏳ Kanal tekshirilmoqda va tarixi yig'ilmoqda...")
        background(add(parts[0], parts[1], False))

    @router.message(Command("add_own"))
    async def add_own_command(message: Message, command: CommandObject) -> None:
        link = (command.args or "").strip()
        if not link or " " in link:
            await sender.text("Yozilishi: /add_own https://t.me/bizning_kanal")
            return
        await sender.text("⏳ Kanal tekshirilmoqda va tarixi yig'ilmoqda...")
        background(add(link, "", True))

    @router.message(Command("channels"))
    async def channels_command(message: Message) -> None:
        lines, buttons = [], []
        with service.db.session() as session:
            sources = session.scalars(select(Source).where(Source.active.is_(True))
                                      .options(joinedload(Source.competitor)).order_by(Source.id)).all()
            for source in sources:
                last = session.scalar(select(func.max(Post.published_at)).where(Post.source_id == source.id))
                own = " (biz)" if source.competitor.is_own else ""
                state = f"⚠️ {esc(source.last_error)}" if source.last_error else "✅ ishlayapti"
                lines.append(f"<b>{esc(source.competitor.name)}</b>{own} — https://t.me/{source.handle}\n"
                             f"{state}\nOxirgi post: {local(last)}, tekshirilgan: {local(source.last_polled_at)}")
                buttons.append([InlineKeyboardButton(text=f"🗑 @{source.handle} ni o'chirish",
                                                     callback_data=f"off:{source.id}")])
        if not lines:
            await sender.text("Hali kanal yo'q. Qo'shish: /add https://t.me/kanal Raqobatchi nomi")
            return
        await sender.text("\n\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons))

    @router.callback_query(F.data.regexp(r"^off:\d+$"))
    async def channel_off(query: CallbackQuery) -> None:
        with service.db.session() as session:
            source = session.get(Source, int(query.data.split(":")[1]))
            if source:
                source.active = False
                handle = source.handle
        await query.answer()
        if source:
            await sender.text(f"@{handle} kuzatuvdan olindi. Yig'ilgan tarix saqlanadi, /add bilan qayta yoqsa bo'ladi.")

    @router.message(Command("products"))
    async def products_command(message: Message) -> None:
        with service.db.session() as session:
            total = session.scalar(select(func.count()).select_from(OwnProduct).where(OwnProduct.archived.is_(False)))
            products = session.scalars(select(OwnProduct).where(OwnProduct.archived.is_(False)).order_by(OwnProduct.category, OwnProduct.name)
                                       .limit(PRODUCTS_SHOWN)).all()
        if not total:
            await sender.text("Mahsulotlar hali yo'q. Excel (.xlsx) yoki CSV fayl yuboring.\n"
                              "Ustunlar: nomi, kategoriya, narx, valyuta, xotira, holat, rang, tannarx, havola")
            return
        lines = [f"<b>Mahsulotlarimiz: {total} ta</b>"]
        lines += [f"• {esc(p.name)} — {format_money(p.price, p.currency) if p.price else 'narxsiz'}" for p in products]
        if total > PRODUCTS_SHOWN:
            lines.append(f"... va yana {total - PRODUCTS_SHOWN} ta")
        lines.append("\nYangilash uchun Excel yoki CSV fayl yuboring.")
        await sender.text("\n".join(lines))

    @router.message(F.document)
    async def upload(message: Message, bot: Bot) -> None:
        document = message.document
        name = document.file_name or ""
        if not name.lower().endswith((".xlsx", ".csv")):
            await sender.text("Faqat .xlsx yoki .csv fayl qabul qilinadi.")
            return
        if (document.file_size or 0) > MAX_UPLOAD:
            await sender.text("Fayl juda katta (5 MB gacha bo'lsin).")
            return
        buffer = io.BytesIO()
        await bot.download(document, destination=buffer)
        try:
            with service.db.session() as session:
                result = import_products(session, name, buffer.getvalue(), service.clock())
                detect_cheaper_now(session, settings, service.clock())
        except ImportFailed as exc:
            await sender.text(f"❌ {esc(str(exc))}")
            return
        text = f"✅ Yuklandi: {result.added} ta yangi, {result.updated} ta yangilandi."
        if result.skipped:
            text += f"\nO'tkazib yuborildi: {len(result.skipped)} ta\n" + "\n".join(map(esc, result.skipped[:10]))
        await sender.text(text)

        async def rematch() -> None:
            await service.match()
            await send_matches(service, sender, only_new=True)

        background(rematch())

    @router.message(Command("price"))
    async def price_command(message: Message, command: CommandObject) -> None:
        query = (command.args or "").strip()
        if not query:
            await sender.text("Yozilishi: /price Samsung A55")
            return
        lines: list[str] = []
        with service.db.session() as session:
            keys = session.scalars(
                select(Offer.product_key).join(Competitor, Competitor.id == Offer.competitor_id)
                .where(usable_offers(), Offer.price.is_not(None), Competitor.is_own.is_(False),
                       Offer.product_key != GENERAL_KEY).distinct()).all()
            for key in search([(key, key) for key in keys], query):
                ours = [p for p in matched_own(session, key) if p.price]
                offers = latest_offers(session, key)
                lines.append(f"\n<b>{esc(offers[0].name_raw)}</b>")
                for own in ours:
                    lines.append(f"Bizda: {format_money(own.price, own.currency)}, {CONDITION_NAMES[own.condition]}")
                rates = Rates(session)
                for offer in sorted(offers, key=lambda o: o.price):
                    note = (" dan" if offer.price_from else "") + f", {CONDITION_NAMES[offer.condition]}"
                    for own in ours:
                        theirs, reasons = compare(own, offer, rates, settings, service.clock())
                        if theirs and not reasons:
                            note += f" ({format_percent(percent_change(own.price, theirs.amount))} bizga nisbatan)"
                            break
                    if is_stale(offer, settings, service.clock()):
                        note += ", eskirgan narx"
                    lines.append(f"• {esc(offer.competitor.name)}: {format_money(offer.price, offer.currency)}{note}, "
                                 f"{local(offer.observed_at)}\n  {offer.post.url}")
            if not lines:
                own_found = search([(p.product_key, p) for p in session.scalars(select(OwnProduct))], query, 3)
                lines = [f"• Bizda: {esc(p.name)} — {format_money(p.price, p.currency)}" for p in own_found if p.price]
                lines.insert(0, "Raqobatchilarda bu mahsulot narxi topilmadi.")
        await sender.text("\n".join(lines).strip())

    @router.message(Command("compare"))
    async def compare_command(message: Message) -> None:
        with service.db.session() as session:
            rows = sorted(comparison(session, settings, service.clock(), True), key=lambda row: -row[2])
        if not rows:
            await sender.text("Solishtiradigan narx yo'q. Moslik tasdiqlangan (/matches), xotira va holat "
                              f"(yangi yoki ishlatilgan) bir xil, narx {settings.stale_days} kundan eski bo'lmasligi kerak.")
            return
        groups = (("🔴 Biz qimmatmiz", [r for r in rows if r[2] >= 0.05]),
                  ("🟢 Biz arzonmiz", [r for r in reversed(rows) if r[2] <= -0.05]),
                  ("⚪️ Narx bir xil", [r for r in rows if abs(r[2]) < 0.05]))
        lines = []
        for title, items in groups:
            if items:
                lines.append(f"\n<b>{title}</b>")
            for own, offer, percent, theirs in items[:30]:
                rate = f", {theirs.rate_date:%d.%m} kursi bilan" if theirs.rate else ""
                lines.append(
                    f"• {esc(own.name)}: bizda {format_money(own.price, own.currency)}, {esc(offer.competitor.name)}da "
                    f"{format_money(offer.price, offer.currency)} ({format_percent(percent)}{rate})\n  {offer.post.url}")
        await sender.text("\n".join(lines).strip())

    @router.message(Command("matches"))
    async def matches_command(message: Message) -> None:
        if not await send_matches(service, sender):
            await sender.text("Tasdiqlanmagan moslik yo'q.")

    @router.callback_query(F.data.regexp(r"^match:\d+:(yes|no)$"))
    async def match_decision(query: CallbackQuery) -> None:
        _, match_id, answer = query.data.split(":")
        with service.db.session() as session:
            found = decide_match(session, settings, int(match_id), answer == "yes", service.clock())
            left = len(pending_matches(session, 1000))
        await query.answer("Saqlandi" if found else "Topilmadi")
        if found and isinstance(query.message, Message):
            mark = "✅ Tasdiqlandi" if answer == "yes" else "❌ Rad etildi"
            await query.message.edit_text(f"{query.message.html_text}\n\n<b>{mark}</b>")
        if found and not left:
            await sender.text("Hamma mosliklar ko'rib chiqildi. Natija: /compare")

    @router.message(Command("report"))
    async def report_command(message: Message, command: CommandObject) -> None:
        kind = (command.args or "").strip().lower()
        if kind not in KINDS:
            await sender.text("Qaysi hisobot kerak?", InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=TITLES[k].split()[0], callback_data=f"report:{k}") for k in KINDS]]))
            return
        await start_report(kind)

    async def start_report(kind: str) -> None:
        await sender.text(f"⏳ {TITLES[kind]} tayyorlanmoqda...")

        async def make() -> None:
            await service.send_report(await service.report(kind), sender.text, sender.photo)

        background(make())

    @router.callback_query(F.data.regexp(r"^report:(daily|weekly|monthly)$"))
    async def report_button(query: CallbackQuery) -> None:
        await query.answer()
        await start_report(query.data.split(":")[1])

    @router.message(Command("alerts"))
    async def alerts_command(message: Message) -> None:
        with service.db.session() as session:
            enabled = alerts_enabled(session)
        state = "yoqilgan" if enabled else "o'chirilgan"
        quiet = "yo'q"
        if settings.quiet_hours:
            quiet = f"{settings.quiet_hours[0]:%H:%M}–{settings.quiet_hours[1]:%H:%M}"
        await sender.text(
            f"Ogohlantirishlar: <b>{state}</b>\n"
            f"Narx o'zgarishi chegarasi: {settings.price_change_percent:g}%\nJim soatlar: {quiet}\n"
            "Tizim xatolari haqidagi xabarlar doim keladi.",
            InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                text="🔕 O'chirish" if enabled else "🔔 Yoqish", callback_data=f"alerts:{'off' if enabled else 'on'}")]]))

    @router.callback_query(F.data.in_({"alerts:on", "alerts:off"}))
    async def alerts_toggle(query: CallbackQuery) -> None:
        enabled = query.data == "alerts:on"
        with service.db.session() as session:
            set_alerts_enabled(session, enabled)
        await query.answer()
        await sender.text("🔔 Ogohlantirishlar yoqildi." if enabled else "🔕 Ogohlantirishlar o'chirildi.")

    @router.message(Command("status"))
    async def status_command(message: Message) -> None:
        await sender.text(status_text(service))

    @router.message()
    async def unknown(message: Message) -> None:
        await sender.text("Buyruq tushunarsiz. Qo'llanma: /help")

    return router


def status_text(service: Service) -> str:
    settings, now = service.settings, service.clock()

    def local(when: Any) -> str:
        return f"{when.astimezone(settings.tz):%d.%m %H:%M}" if when else "hali yo'q"

    with service.db.session() as session:
        channels = session.scalar(select(func.count()).select_from(Source).where(Source.active.is_(True)))
        broken = session.scalar(select(func.count()).select_from(Source).where(
            Source.active.is_(True), Source.last_error.is_not(None)))
        posts = session.scalar(select(func.count()).select_from(Post))
        offers = session.scalar(select(func.count()).select_from(Offer).where(usable_offers()))
        queued = queue_size(session)
        last_poll = get_time_state(session, "last_poll_at")
        blocked = get_time_state(session, "collect_blocked_until")
        errors = session.scalars(select(ErrorEvent).order_by(ErrorEvent.id.desc()).limit(3)).all()
    lines = [
        "<b>Tizim holati</b>",
        f"Kanallar: {channels} ta" + (f", xato bilan: {broken} ta" if broken else ""),
        f"Oxirgi tekshiruv: {local(last_poll)}",
        f"Postlar: {posts} ta, tekshirilgan takliflar: {offers} ta",
        f"Navbatdagi postlar: {queued} ta",
    ]
    if blocked and blocked > now:
        lines.append(f"⏳ Telegram cheklovi: {local(blocked)} gacha")
    llm = service.llm
    if hasattr(llm, "calls_today"):
        reserve = ", 1 ta kunlik hisobot uchun zaxirada" if (
            settings.daily_report and not llm.calls_today(PURPOSE_DAILY)) else ""
        lines.append(f"Bugungi Claude chaqiruvlari: {llm.calls_today()}/{settings.max_llm_calls}{reserve}")
        until = llm.blocked_until()
        lines.append(f"Claude limiti: {'⏸ ' + local(until) + ' gacha kutilmoqda' if until else '✅ ochiq'}")
    if errors:
        lines += ["", "<b>Oxirgi xatolar</b>"]
        lines += [f"• {local(e.created_at)} {esc(e.component)}: {esc(e.message[:150])}" for e in errors]
    return "\n".join(lines)


def make_bot(token: str, **kwargs: Any) -> Bot:
    return Bot(token, default=DefaultBotProperties(
        parse_mode="HTML", link_preview=LinkPreviewOptions(is_disabled=True)), **kwargs)


def build_dispatcher(service: Service, sender: Sender) -> Dispatcher:
    dispatcher = Dispatcher()
    guard = OwnerOnly(service.settings.owner_id)
    dispatcher.message.outer_middleware(guard)
    dispatcher.callback_query.outer_middleware(guard)
    dispatcher.include_router(build_router(service, sender))
    return dispatcher


async def set_commands(bot: Bot) -> None:
    await bot.set_my_commands([BotCommand(command=name, description=text) for name, text in COMMANDS])
