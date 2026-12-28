"""API of the market pages: products, review, sources, analytics, reports.

Nothing here calls Claude directly. Adding a channel and creating a report need the running
bot process (``service``); with ``python -m analyst web`` those two answer 409.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Awaitable, Callable, Literal, Optional
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from ..analytics import analytics, export_excel, image_data, iso, match_names, newest_posts, offer_data, product_data, product_detail, product_list
from ..config import Settings
from ..db import Database, Offer, OwnProduct, OwnProductImage, Post, PostImage, PriceReview, ProductMatch, Report, Source
from ..detect import detect_cheaper_now
from ..images import MAX_BYTES, ImageRejected, ImageStore, own_photos, post_photos, read_picture
from ..matching import decide_match, find_candidates, propose_sure
from ..pricing import competitor_offers, pricing, product_pricing
from ..products import (
    ImportFailed, ProductData, add_completeness_warning, check_product, import_products, plan_import,
    save_product,
)
from ..quality import REVIEW, Market, review_price
from ..reports import KINDS, TITLES
from ..service import AddError, Service
from .auth import Principal
from .reportview import parse_report

log = logging.getLogger(__name__)
MAX_UPLOAD = 5 * 1024 * 1024
MAX_PREVIEW = 500
MAX_PHOTOS = 20  # of one product
Angle = Literal["", "front", "back", "side", "other"]
NEEDS_BOT = "Buning uchun dastur to'liq ishlashi kerak: python -m analyst run"


class ProductBody(BaseModel):
    name: str = Field(max_length=300)
    category: str = Field(max_length=100)
    price: str = Field(max_length=50)
    currency: str = Field(max_length=10)
    storage: str = Field("", max_length=20)
    condition: str = Field("", max_length=20)
    color: str = Field("", max_length=100)
    cost: str = Field("", max_length=50)
    url: str = Field("", max_length=500)


class QuickBody(BaseModel):
    """Only the given fields change."""

    price: Optional[str] = Field(None, max_length=50)
    cost: Optional[str] = Field(None, max_length=50)
    condition: Optional[Literal["new", "used"]] = None


class ArchiveBody(BaseModel):
    archived: bool


class ImageBody(BaseModel):
    angle: Angle = ""
    color: str = Field("", max_length=100)


class MatchBody(BaseModel):
    decision: Literal["same", "different", "undo"]


class PriceBody(BaseModel):
    decision: Literal["correct", "wrong", "fix", "undo"]
    price: Optional[float] = Field(None, gt=0, lt=1e13)
    currency: Optional[Literal["UZS", "USD", "RUB"]] = None


class SourceBody(BaseModel):
    link: str = Field(min_length=1, max_length=200)
    name: str = Field("", max_length=200)
    own: bool = False


class ActiveBody(BaseModel):
    active: bool


class ReportBody(BaseModel):
    kind: Literal["daily", "weekly", "monthly"]


class Jobs:
    """Long work in the background; the page asks for the state."""

    def __init__(self) -> None:
        self.state: dict[str, dict[str, Any]] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def running(self, prefix: str) -> bool:
        return any(name.startswith(prefix) and item["state"] == "running" for name, item in self.state.items())

    def start(self, name: str, work: Callable[[], Awaitable[str]]) -> None:
        self.state[name] = {"state": "running", "message": ""}

        async def guarded() -> None:
            try:
                self.state[name] = {"state": "done", "message": await work()}
            except AddError as exc:
                self.state[name] = {"state": "failed", "message": str(exc)}
            except Exception:
                log.exception("Website job failed: %s", name)
                self.state[name] = {"state": "failed", "message": "Kutilmagan xato. Tafsiloti data/analyst.log faylida."}

        task = asyncio.create_task(guarded())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


def add_market_routes(router: APIRouter, db: Database, settings: Settings, clock: Callable[[], datetime],
                      service: Optional[Service], signed_in: Callable[..., Principal]) -> None:
    jobs = Jobs()
    store = ImageStore(settings)

    def need_service() -> Service:
        if service is None:
            raise HTTPException(409, NEEDS_BOT)
        return service

    def found(value: Any) -> Any:
        if value is None:
            raise HTTPException(404, "Topilmadi. Sahifani yangilang.")
        return value

    def after_change(session: Session, product_id: Optional[int] = None) -> None:
        """Propose sure matches and re-check prices after our products have changed."""
        propose_sure(session, find_candidates(session), clock())
        detect_cheaper_now(session, settings, clock(), product_id)

    # --- prices ---

    @router.get("/pricing")
    def prices(q: str = Query("", max_length=200)) -> dict[str, Any]:
        with db.session() as session:
            return pricing(session, settings, clock(), q)

    @router.get("/pricing/{product_id}")
    def one_price(product_id: int) -> dict[str, Any]:
        with db.session() as session:
            own = found(session.get(OwnProduct, product_id))
            return product_pricing(session, own, Market(session, settings, clock()).listings(own))

    @router.get("/offers")
    def offers(q: str = Query("", max_length=200), condition: Literal["", "new", "used"] = "",
               page: int = Query(1, ge=1, le=10_000)) -> dict[str, Any]:
        with db.session() as session:
            return competitor_offers(session, clock(), q, condition, page)

    # --- products ---

    @router.get("/products")
    def products(q: str = Query("", max_length=200), category: str = Query("", max_length=100),
                 archived: bool = False, page: int = Query(1, ge=1, le=10_000)) -> dict[str, Any]:
        with db.session() as session:
            return product_list(session, settings, clock(), query=q, category=category, archived=archived, page=page)

    @router.get("/products/{product_id}")
    def product(product_id: int) -> dict[str, Any]:
        with db.session() as session:
            return found(product_detail(session, settings, clock(), product_id))

    def checked(body: ProductBody) -> ProductData:
        data = check_product(body.model_dump())
        if not data.category:
            data.errors.append("kategoriya yo'q")
        if data.errors:
            raise HTTPException(422, "Tuzating: " + ", ".join(data.errors) + ".")
        add_completeness_warning(data)
        return data

    def refuse_duplicate(session: Session, data: ProductData, product_id: Optional[int]) -> None:
        twin = session.scalar(select(OwnProduct).where(
            OwnProduct.product_key == data.key, OwnProduct.condition == data.condition, OwnProduct.id != (product_id or 0)))
        if twin:
            where = " (arxivda)" if twin.archived else ""
            raise HTTPException(409, f"Bunday mahsulot bor{where}: {twin.name}. O'shani tahrirlang.")

    @router.post("/products", status_code=201)
    def create_product(body: ProductBody) -> dict[str, Any]:
        data = checked(body)
        with db.session() as session:
            refuse_duplicate(session, data, None)
            saved = save_product(session, data, clock())
            after_change(session, saved.id)
            return product_data(saved) | {"warnings": data.warnings}

    @router.put("/products/{product_id}")
    def update_product(product_id: int, body: ProductBody) -> dict[str, Any]:
        data = checked(body)
        with db.session() as session:
            existing = found(session.get(OwnProduct, product_id))
            refuse_duplicate(session, data, product_id)
            saved = save_product(session, data, clock(), existing)
            after_change(session, saved.id)
            return product_data(saved) | {"warnings": data.warnings}

    @router.patch("/products/{product_id}")
    def quick_change(product_id: int, body: QuickBody) -> dict[str, Any]:
        with db.session() as session:
            own = found(session.get(OwnProduct, product_id))
            if own.archived:
                raise HTTPException(409, "Mahsulot arxivda. Avval arxivdan qaytaring.")
            fields = ("name", "category", "price", "currency", "storage", "condition", "color", "cost", "url")
            data = check_product({name: getattr(own, name) for name in fields} | body.model_dump(exclude_none=True))
            if data.errors:
                raise HTTPException(422, "Tuzating: " + ", ".join(data.errors) + ".")
            refuse_duplicate(session, data, product_id)
            saved = save_product(session, data, clock(), own)
            after_change(session, saved.id)
            return product_data(saved)

    @router.post("/products/{product_id}/archive")
    def archive_product(product_id: int, body: ArchiveBody) -> dict[str, Any]:
        with db.session() as session:
            existing = found(session.get(OwnProduct, product_id))
            existing.archived = body.archived
            return product_data(existing)

    async def body_up_to(request: Request, limit: int) -> bytes:
        content = bytearray()
        async for chunk in request.stream():
            content += chunk
            if len(content) > limit:
                raise HTTPException(413, f"Fayl juda katta ({limit // 1024 // 1024} MB gacha bo'lsin).")
        return bytes(content)

    async def upload(request: Request) -> tuple[str, bytes]:
        return unquote(request.headers.get("x-filename", ""))[:200], await body_up_to(request, MAX_UPLOAD)

    # --- photos ---

    @router.post("/products/{product_id}/images", status_code=201)
    async def add_image(product_id: int, request: Request, angle: Angle = "") -> dict[str, Any]:
        content = await body_up_to(request, MAX_BYTES)

        def work() -> dict[str, Any]:
            picture = read_picture(content)
            with db.session() as session:
                product = found(session.get(OwnProduct, product_id))
                images = own_photos(session, {product.id}).get(product.id, [])
                if any(image.file == picture.file for image in images):
                    raise HTTPException(409, "Bu rasm allaqachon yuklangan.")
                if len(images) >= MAX_PHOTOS:
                    raise HTTPException(409, f"Bitta mahsulotga {MAX_PHOTOS} tagacha rasm yuklanadi.")
                store.save(picture)
                image = OwnProductImage(own_product_id=product.id, angle=angle, color=product.color, file=picture.file,
                                        phash=picture.phash, width=picture.width, height=picture.height, created_at=clock())
                session.add(image)
                session.flush()
                return image_data(image)
        try:
            return await asyncio.to_thread(work)
        except ImageRejected as exc:
            raise HTTPException(422, str(exc)) from None

    @router.put("/images/own/{image_id}")
    def change_image(image_id: int, body: ImageBody) -> dict[str, Any]:
        with db.session() as session:
            image = found(session.get(OwnProductImage, image_id))
            image.angle, image.color = body.angle, " ".join(body.color.split())
            return image_data(image)

    @router.delete("/images/own/{image_id}", status_code=204)
    def delete_image(image_id: int) -> None:
        with db.session() as session:
            image = found(session.get(OwnProductImage, image_id))
            session.delete(image)
            store.delete_unused(session, image.file)

    @router.get("/images/{kind}/{image_id}")
    def show_image(kind: Literal["own", "post"], image_id: int, small: bool = False) -> Response:
        with db.session() as session:
            image = found(session.get(OwnProductImage if kind == "own" else PostImage, image_id))
            path = store.path(image.file, small) if image.file else None
        if path is None or not path.is_file():
            raise HTTPException(404, "Rasm saqlanmagan yoki o'chirilgan.")
        return FileResponse(path, media_type="image/jpeg")

    @router.post("/import/preview")
    async def preview(file: tuple[str, bytes] = Depends(upload)) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            with db.session() as session:
                plan = plan_import(session, *file)
                counts = {action: sum(row.action == action for row in plan) for action in ("add", "update", "same", "error")}
                order = {"error": 0, "update": 1, "add": 2, "same": 3}
                rows = [{"line": row.line, "action": row.action, "name": row.data.name, "price": row.data.price,
                         "currency": row.data.currency, "changes": row.changes, "errors": row.data.errors,
                         "warnings": row.data.warnings}
                        for row in sorted(plan, key=lambda row: (order[row.action], row.line))[:MAX_PREVIEW]]
                return {"counts": counts, "rows": rows, "total": len(plan)}
        try:
            return await asyncio.to_thread(work)
        except ImportFailed as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/import")
    async def import_file(file: tuple[str, bytes] = Depends(upload)) -> dict[str, Any]:
        def work() -> dict[str, Any]:
            with db.session() as session:
                result = import_products(session, *file, clock())
                after_change(session)
                return {"added": result.added, "updated": result.updated, "skipped": len(result.skipped)}
        try:
            return await asyncio.to_thread(work)
        except ImportFailed as exc:
            raise HTTPException(422, str(exc)) from None

    # --- review ---

    @router.get("/review")
    def review() -> dict[str, Any]:
        with db.session() as session:
            pairs = session.scalars(select(ProductMatch).join(OwnProduct).where(
                ProductMatch.confirmed.is_(False), ProductMatch.rejected.is_(False), OwnProduct.archived.is_(False))
                .options(joinedload(ProductMatch.own_product))
                .order_by(ProductMatch.confidence.desc(), ProductMatch.id).limit(100)).all()
            names = match_names(session, {pair.competitor_product_key for pair in pairs})
            prices = session.scalars(select(Offer).where(Offer.data_status == REVIEW, Offer.price.is_not(None))
                                     .options(joinedload(Offer.competitor), joinedload(Offer.post))
                                     .order_by(Offer.observed_at.desc(), Offer.id.desc()).limit(100)).all()
            decided = session.scalars(select(ProductMatch).where(ProductMatch.decided_at.is_not(None))
                                      .options(joinedload(ProductMatch.own_product))
                                      .order_by(ProductMatch.decided_at.desc(), ProductMatch.id.desc()).limit(10)).all()
            names |= match_names(session, {pair.competitor_product_key for pair in decided})
            latest = select(func.max(PriceReview.id)).group_by(PriceReview.offer_id)
            reviewed = session.execute(
                select(PriceReview, Offer).join(Offer, Offer.id == PriceReview.offer_id)
                .where(PriceReview.id.in_(latest), PriceReview.decision != "undo", Offer.data_status != REVIEW)
                .options(joinedload(Offer.competitor), joinedload(Offer.post))
                .order_by(PriceReview.id.desc()).limit(10)).all()

            ours = own_photos(session, {pair.own_product_id for pair in pairs})
            newest = newest_posts(session, {pair.competitor_product_key for pair in pairs})
            photos = post_photos(session, set(newest.values()) | {offer.post_id for offer in prices})

            def pair_data(pair: ProductMatch) -> dict[str, Any]:
                name, url = names.get(pair.competitor_product_key, (pair.competitor_product_key, None))
                return {"id": pair.id, "own_id": pair.own_product_id, "own": pair.own_product.name, "theirs": name,
                        "url": url, "similarity": round(pair.confidence * 100), "method": pair.method,
                        "same": pair.confirmed, "decided_at": iso(pair.decided_at)}

            return {
                "matches": [pair_data(pair) | {
                    "own_images": [image.id for image in ours.get(pair.own_product_id, [])],
                    "their_images": photos.get(newest.get(pair.competitor_product_key, 0), [])} for pair in pairs],
                "prices": [offer_data(offer) | {"reason": offer.review_reason, "text": offer.post.text[:1500],
                                               "images": photos.get(offer.post_id, [])}
                           for offer in prices],
                "decided_matches": [pair_data(pair) for pair in decided],
                "decided_prices": [offer_data(offer) | {"decision": row.decision, "old_price": row.old_price,
                                                        "old_currency": row.old_currency}
                                   for row, offer in reviewed],
            }

    @router.post("/review/matches/{match_id}", status_code=204)
    def decide(match_id: int, body: MatchBody) -> None:
        same = {"same": True, "different": False, "undo": None}[body.decision]
        with db.session() as session:
            if not decide_match(session, settings, match_id, same, clock()):
                found(None)

    @router.post("/review/prices/{offer_id}", status_code=204)
    def decide_price(offer_id: int, body: PriceBody, principal: Principal = Depends(signed_in)) -> None:
        if body.decision == "fix" and not (body.price and body.currency):
            raise HTTPException(422, "To'g'ri narx va valyutani yozing.")
        with db.session() as session:
            try:
                found(review_price(session, offer_id, body.decision, principal.username, clock(), settings,
                                   body.price, body.currency))
            except ValueError:
                raise HTTPException(422, "Valyuta noma'lum. «Narxni tuzatish» orqali ko'rsating.") from None
            detect_cheaper_now(session, settings, clock())

    # --- sources ---

    @router.get("/sources")
    def sources() -> dict[str, Any]:
        with db.session() as session:
            stats = {source_id: (count, last) for source_id, count, last in session.execute(
                select(Post.source_id, func.count(), func.max(Post.published_at)).group_by(Post.source_id))}
            rows = session.scalars(select(Source).options(joinedload(Source.competitor))
                                   .order_by(Source.active.desc(), Source.id)).all()
            return {
                "items": [{"id": row.id, "name": row.competitor.name, "is_own": row.competitor.is_own,
                           "platform": row.platform, "handle": row.handle, "url": f"https://t.me/{row.handle}",
                           "active": row.active, "error": row.last_error, "last_polled_at": iso(row.last_polled_at),
                           "posts": stats.get(row.id, (0, None))[0], "last_post_at": iso(stats.get(row.id, (0, None))[1])}
                          for row in rows],
                "limit": settings.max_channels, "can_add": service is not None, "job": jobs.state.get("source"),
            }

    @router.post("/sources", status_code=202)
    async def add_source(body: SourceBody) -> dict[str, bool]:
        worker = need_service()
        if jobs.running("source"):
            raise HTTPException(409, "Boshqa kanal qo'shilmoqda. U tugashini kuting.")

        async def work() -> str:
            source, added = await worker.add_channel(body.link.strip(), body.name.strip(), own=body.own)

            async def rest() -> str:  # may take minutes; the channel is already visible
                await worker.update_rates()
                await worker.extract()
                await worker.update_rates()
                await worker.match()
                await worker.collect_images()
                return ""

            jobs.start("extract", rest)
            return f"@{source.handle} qo'shildi, {added} ta post yig'ildi. Narxlar ajratilmoqda."

        jobs.start("source", work)
        return {"started": True}

    @router.post("/sources/{source_id}/active", status_code=204)
    def set_active(source_id: int, body: ActiveBody) -> None:
        with db.session() as session:
            source = found(session.get(Source, source_id))
            if body.active and not source.active:
                active = session.scalar(select(func.count()).select_from(Source).where(Source.active.is_(True))) or 0
                if active >= settings.max_channels:
                    raise HTTPException(409, f"Kanallar chegarasiga yetdi ({settings.max_channels} ta). "
                                             "Avval bittasini to'xtating.")
            source.active = body.active

    # --- analytics and reports ---

    @router.get("/analytics")
    def analytics_page() -> dict[str, Any]:
        with db.session() as session:
            return analytics(session, settings, clock())

    @router.get("/export.xlsx")
    def export() -> Response:
        with db.session() as session:
            content = export_excel(session, settings, clock())
        name = f"narxlar-{clock().astimezone(settings.tz):%Y-%m-%d}.xlsx"
        return Response(content, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    def report_data(row: Report) -> dict[str, Any]:
        return {"id": row.id, "kind": row.kind, "title": TITLES[row.kind], "period_start": iso(row.period_start),
                "period_end": iso(row.period_end), "created_at": iso(row.created_at)}

    @router.get("/reports")
    def reports(page: int = Query(1, ge=1, le=10_000)) -> dict[str, Any]:
        with db.session() as session:
            total = session.scalar(select(func.count()).select_from(Report)) or 0
            rows = session.scalars(select(Report).order_by(Report.id.desc()).limit(30).offset((page - 1) * 30)).all()
            return {"items": [report_data(row) for row in rows], "total": total, "size": 30,
                    "can_create": service is not None,
                    "jobs": {kind: jobs.state.get(f"report:{kind}") for kind in KINDS}}

    @router.get("/reports/{report_id}")
    def report(report_id: int) -> dict[str, Any]:
        with db.session() as session:
            row = found(session.get(Report, report_id))
            return report_data(row) | {"sections": parse_report(row.text)}

    @router.post("/reports", status_code=202)
    async def create_report(body: ReportBody) -> dict[str, bool]:
        worker = need_service()
        if jobs.running("report:"):
            raise HTTPException(409, "Hisobot tayyorlanmoqda. U tugashini kuting.")

        async def work() -> str:
            created = await worker.report(body.kind)
            return str(created.id)

        jobs.start(f"report:{body.kind}", work)
        return {"started": True}


