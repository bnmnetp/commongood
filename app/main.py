import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import routes_admin, routes_auth, routes_items, routes_loans
from .config import get_settings
from .db import Base, SessionLocal, engine
from .services import seed_categories
from .web import LoginRequired, redirect, render

logging.basicConfig(level=logging.INFO)


def init_db() -> None:
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        seed_categories(db)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="Common Good", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(SessionMiddleware, secret_key=s.secret_key, session_cookie="cg_session",
                       max_age=60 * 60 * 24 * 60, same_site="lax", https_only=s.https_only_cookies)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    for r in (routes_auth, routes_items, routes_loans, routes_admin):
        app.include_router(r.router)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/about")
    def about(request: Request):
        return render(request, "about.html")

    @app.exception_handler(LoginRequired)
    async def login_required(request: Request, exc: LoginRequired):
        uid = request.session.get("uid")
        if uid:  # signed in but email not yet confirmed
            return render(request, "auth/check_email.html", {"email": "", "user": None}, 403)
        nxt = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        return redirect("/login" + (f"?next={quote(nxt)}" if nxt != "/" else ""))

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        messages = {404: "We couldn't find that page. It may have been removed, or the item may be lent out."}
        msg = messages.get(exc.status_code) or (exc.detail if isinstance(exc.detail, str) else "Something went wrong.")
        return render(request, "error.html", {"message": msg}, exc.status_code)

    return app


app = create_app()
