"""HTTP layer. Every /api route requires a session unless it is on the public router."""

from __future__ import annotations

import hmac
import mimetypes
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..config import Settings
from ..db import Database, utcnow
from ..service import Service
from . import auth
from .market import add_market_routes
from .overview import overview

STATIC_DIR = Path(__file__).parent / "static"
# Windows takes these from the registry, where another program may have changed them.
for _type, _ending in (("text/javascript", ".js"), ("text/css", ".css"), ("image/svg+xml", ".svg"),
                       ("font/woff2", ".woff2")):
    mimetypes.add_type(_type, _ending)

COOKIE = "analyst_session"
EDITORS = ("owner", "admin")  # a viewer can only read
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
HOSTS = ["localhost", "127.0.0.1"]  # other names are refused (DNS rebinding)
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
                               "form-action 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=100)
    password: str = Field(min_length=1, max_length=auth.MAX_PASSWORD)


def create_app(db: Database, settings: Settings, service: Optional[Service] = None, *, clock: Callable[[], datetime] = utcnow,
               static_dir: Path = STATIC_DIR) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else ""

    def signed_in(request: Request) -> auth.Principal:
        principal = auth.authenticate(db, request.cookies.get(COOKIE), clock())
        if principal is None:
            raise HTTPException(401, "Avval tizimga kiring.")
        if request.method not in SAFE_METHODS:
            sent = request.headers.get("x-csrf-token", "")
            if not hmac.compare_digest(sent.encode(), principal.csrf.encode()):
                raise HTTPException(403, "So'rov tasdiqlanmadi. Sahifani yangilang.")
            if principal.role not in EDITORS and request.url.path != "/api/logout":
                raise HTTPException(403, "Sizda o'zgartirish huquqi yo'q.")
        return principal

    def me(principal: auth.Principal) -> dict[str, Any]:
        return {"username": principal.username, "role": principal.role, "csrf": principal.csrf,
                "timezone": settings.timezone}

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable) -> Response:
        origin = request.headers.get("origin")
        if request.method not in SAFE_METHODS and origin and origin != f"{request.url.scheme}://{request.url.netloc}":
            response: Response = JSONResponse({"detail": "So'rov boshqa saytdan keldi."}, 403)
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        # The default handler echoes the input, which may contain a password.
        return JSONResponse({"detail": "Ma'lumot to'liq yoki to'g'ri emas."}, 422)

    public = APIRouter(prefix="/api")
    private = APIRouter(prefix="/api", dependencies=[Depends(signed_in)])

    @public.get("/setup")
    def setup() -> dict[str, bool]:
        """Lets the login page explain the first step before any password exists."""
        return {"ready": auth.has_users(db)}

    @public.post("/login")
    def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
        now = clock()
        try:
            token = auth.login(db, body.username, body.password, client_ip(request), now)
        except auth.TooManyAttempts as exc:
            raise HTTPException(429, str(exc)) from None
        except auth.WrongCredentials as exc:
            raise HTTPException(401, str(exc)) from None
        principal = auth.authenticate(db, token, now)
        assert principal is not None
        response.set_cookie(COOKIE, token, max_age=int(auth.ABSOLUTE_LIMIT.total_seconds()), httponly=True,
                            samesite="strict", secure=request.url.scheme == "https", path="/")
        return me(principal)

    @private.get("/me")
    def current(principal: auth.Principal = Depends(signed_in)) -> dict[str, Any]:
        return me(principal)

    @private.post("/logout", status_code=204)
    def logout(request: Request, response: Response, principal: auth.Principal = Depends(signed_in)) -> None:
        auth.logout(db, request.cookies[COOKIE], principal, client_ip(request), clock())
        response.delete_cookie(COOKIE, path="/", httponly=True, samesite="strict")

    @private.get("/overview")
    def home() -> dict[str, Any]:
        return overview(db, settings, clock())

    add_market_routes(private, db, settings, clock, service, signed_in)
    app.include_router(public)
    app.include_router(private)

    if (static_dir / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=static_dir / "assets"))

    @app.get("/{path:path}")
    def page(path: str) -> Response:
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "Topilmadi.")
        index = static_dir / "index.html"
        if not index.is_file():
            return PlainTextResponse("The website is not built. See README: Website.", 503)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})

    return app
