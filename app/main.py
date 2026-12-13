"""FastAPI app: connect button, dashboard, daily sync endpoints."""
from __future__ import annotations

import base64
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select, update

from . import oauth
from .analytics import build_dashboard
from .config import settings
from .db import SessionLocal, init_db
from .ig_client import IGError
from .mock import seed_mock
from .models import Account, AppState, IGAccount, Media, SyncLog, TokenStore
from .sync import active_account_id, run_sync

BASE_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


# --------------------------------------------------------------- formatting
def _num(value):
    try:
        return f"{int(round(float(value))):,}"
    except (TypeError, ValueError):
        return "—"


def _compact(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return "—"
    for unit, div in (("M", 1_000_000), ("K", 1_000)):
        if abs(n) >= div:
            text = f"{n / div:.1f}".rstrip("0").rstrip(".")
            return f"{text}{unit}"
    return f"{int(round(n)):,}"


def _pct(value):
    try:
        return f"{float(value):.1f}%"
    except (TypeError, ValueError):
        return "—"


def _signed(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    return f"{'+' if v >= 0 else ''}{v:.0f}%"


templates.env.filters["num"] = _num
templates.env.filters["compact"] = _compact
templates.env.filters["pct"] = _pct
templates.env.filters["signed"] = _signed


# ------------------------------------------------------------------ helpers
def _scheduled_sync() -> None:
    with SessionLocal() as session:
        try:
            if settings.mock:
                seed_mock(session)
            else:
                run_sync(session)
        except Exception:  # noqa: BLE001 - a failed cron run must not kill the scheduler
            pass


def connection_state(session) -> dict:
    row = session.get(TokenStore, 1)
    active = active_account_id(session)
    account = session.get(Account, active) if active else None
    if account is None:
        account = session.execute(select(Account)).scalars().first()
    oauth_token = bool(row and row.access_token)
    env_token = bool(settings.ig_access_token)
    source = "oauth" if oauth_token else ("env" if env_token else None)
    return {
        "connected": bool(source),
        "source": source,
        "username": (account.username if account else None),
        "ig_user_id": (row.ig_user_id if oauth_token else settings.ig_user_id) or "",
        "expires_at": row.expires_at.isoformat()[:10] if (row and row.expires_at) else None,
        "login_mode": oauth.login_mode(),
        "configured": oauth.is_configured(),
        "mock": settings.mock,
    }


def _sync_token_ok(request: Request) -> bool:
    supplied = request.headers.get("x-sync-token") or request.query_params.get("token") or ""
    return bool(supplied) and secrets.compare_digest(supplied, settings.sync_secret)


# --------------------------------------------------------------- sync runner
# Sync me har reel ka API call hota hai, isliye ise background me chalate hain:
# button turant response deta hai, data 1-2 minute me banta hai.
_sync_state: dict = {"running": False, "started_at": None, "last": None}
_sync_guard = threading.Lock()


def _sync_worker() -> None:
    try:
        with SessionLocal() as session:
            result = seed_mock(session) if settings.mock else run_sync(session)
        _sync_state["last"] = result
    except Exception as exc:  # noqa: BLE001 - worker thread must never die silently
        _sync_state["last"] = {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"]}
    finally:
        _sync_state["running"] = False


def start_sync() -> bool:
    """Returns False if a sync is already running."""
    with _sync_guard:
        if _sync_state["running"]:
            return False
        _sync_state["running"] = True
        _sync_state["started_at"] = datetime.utcnow().isoformat(timespec="seconds")
    threading.Thread(target=_sync_worker, daemon=True).start()
    return True


# ------------------------------------------------------------------ lifespan
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    scheduler = None
    if settings.enable_scheduler:
        try:
            from apscheduler.schedulers.background import BackgroundScheduler

            scheduler = BackgroundScheduler(timezone=settings.sync_tz)
            scheduler.add_job(
                _scheduled_sync,
                "cron",
                hour=settings.sync_hour,
                minute=15,
                id="daily-sync",
                replace_existing=True,
            )
            scheduler.start()
        except Exception:  # noqa: BLE001
            scheduler = None
    yield
    if scheduler:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Reel Analytics", lifespan=lifespan)


@app.middleware("http")
async def basic_auth(request: Request, call_next):
    path = request.url.path
    if path in ("/health", "/favicon.ico"):
        return await call_next(request)
    if path == "/sync" and _sync_token_ok(request):
        return await call_next(request)
    if not settings.dashboard_password:
        return await call_next(request)

    header = request.headers.get("authorization", "")
    if header.startswith("Basic "):
        try:
            decoded = base64.b64decode(header[6:]).decode()
            _, _, password = decoded.partition(":")
        except Exception:  # noqa: BLE001
            password = ""
        if secrets.compare_digest(password, settings.dashboard_password):
            return await call_next(request)

    return Response(
        "Login required",
        status_code=401,
        headers={"WWW-Authenticate": 'Basic realm="reel-analytics"'},
    )


# ------------------------------------------------------------------- routes
@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request, connected: int = 0, syncing: int = 0, error: str | None = None):
    with SessionLocal() as session:
        if settings.mock and session.execute(select(Media.id).limit(1)).first() is None:
            seed_mock(session)
        active = active_account_id(session)
        data = build_dashboard(session, account_id=active)
        conn = connection_state(session)
        accounts = session.execute(select(IGAccount).order_by(IGAccount.username)).scalars().all()
        accounts = [{"id": a.id, "username": a.username} for a in accounts]

    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "d": data,
            "conn": conn,
            "connected_flag": bool(connected),
            "syncing": bool(syncing) or _sync_state["running"],
            "error": error,
            "redirect_uri": _redirect_uri(request),
            "accounts": accounts,
            "active_id": active,
        },
    )


def _redirect_uri(request: Request) -> str:
    if settings.public_base_url:
        return settings.public_base_url.rstrip("/") + "/callback"
    return str(request.base_url).rstrip("/") + "/callback"


@app.get("/connect")
async def connect(request: Request):
    """The button on the page lands here -> Instagram's permission screen."""
    try:
        url = oauth.authorize_url(_redirect_uri(request), state=secrets.token_urlsafe(16))
    except IGError as exc:
        return RedirectResponse(f"/?error={str(exc)}", status_code=303)

    response = RedirectResponse(url, status_code=302)
    # state is stored in a short-lived cookie and checked on the way back
    state = url.split("state=")[-1].split("&")[0]
    response.set_cookie("ig_oauth_state", state, max_age=600, httponly=True, samesite="lax")
    return response


@app.get("/callback")
async def callback(request: Request, code: str | None = None, state: str | None = None, error: str | None = None, error_description: str | None = None):
    """Instagram sends the user back here with ?code=..."""
    if error:
        return RedirectResponse(f"/?error={error_description or error}", status_code=303)
    if not code:
        return RedirectResponse("/?error=Authorization%20code%20missing", status_code=303)

    expected = request.cookies.get("ig_oauth_state")
    if expected and state and not secrets.compare_digest(expected, state):
        return RedirectResponse("/?error=State%20mismatch%2C%20dobara%20try%20karein", status_code=303)

    try:
        tokens = oauth.exchange_code(code, _redirect_uri(request))
    except Exception as exc:  # noqa: BLE001 - show the real reason to the user
        return RedirectResponse(f"/?error={str(exc)[:180]}", status_code=303)

    with SessionLocal() as session:
        row = session.get(TokenStore, 1) or TokenStore(id=1)
        row.access_token = tokens["access_token"]
        row.ig_user_id = tokens.get("ig_user_id") or None
        row.expires_at = oauth.expiry_from(tokens.get("expires_in"))
        row.updated_at = datetime.utcnow()
        session.merge(row)
        session.commit()

        if tokens.get("ig_user_id") and not settings.ig_user_id:
            settings.ig_user_id = tokens["ig_user_id"]

    # pehla sync background me chalta hai, warna callback page hang ho jata hai
    start_sync()

    return RedirectResponse("/?connected=1", status_code=303)


@app.post("/account")
async def switch_account(request: Request):
    """Dashboard ke dropdown se doosra Instagram account chunna."""
    form = await request.form()
    new_id = (form.get("ig_account_id") or "").strip()
    if new_id:
        with SessionLocal() as session:
            old_id = active_account_id(session)
            if old_id:
                session.execute(
                    update(Media).where(Media.account_id.is_(None)).values(account_id=old_id)
                )
            row = session.get(AppState, "active_ig_user_id") or AppState(key="active_ig_user_id")
            row.value = new_id
            session.merge(row)
            session.commit()
        start_sync()  # naye account ka data turant khींchne lagta hai
    return RedirectResponse("/?syncing=1", status_code=303)


@app.post("/disconnect")
async def disconnect():
    with SessionLocal() as session:
        row = session.get(TokenStore, 1)
        if row:
            session.delete(row)
            session.commit()
    return RedirectResponse("/", status_code=303)


@app.post("/sync")
async def sync_post(request: Request):
    started = start_sync()
    if "application/json" in (request.headers.get("accept") or ""):
        return JSONResponse({"started": started, "running": True})
    return RedirectResponse("/?syncing=1", status_code=303)


@app.get("/sync")
async def sync_get(request: Request):
    """Cron / GitHub Actions ke liye: GET /sync?token=<SYNC_SECRET>"""
    started = start_sync()
    return JSONResponse(
        {
            "started": started,
            "running": True,
            "note": "Sync background me chal raha hai. 1-2 minute baad /api/dashboard dekhein.",
        }
    )


@app.get("/api/status")
async def api_status():
    with SessionLocal() as session:
        conn = connection_state(session)
        active = active_account_id(session)
        log = (
            session.execute(select(SyncLog).order_by(SyncLog.id.desc()).limit(1))
            .scalars()
            .first()
        )
        accounts = session.execute(select(IGAccount)).scalars().all()
    return {
        "running": _sync_state["running"],
        "started_at": _sync_state["started_at"],
        "last_result": _sync_state["last"],
        "connected": conn["connected"],
        "active_account": active,
        "known_accounts": [{"id": a.id, "username": a.username} for a in accounts],
        "last_sync_db": (
            {
                "at": log.finished_at.isoformat() if log.finished_at else None,
                "status": log.status,
                "message": log.message,
                "reels": log.reels_synced,
            }
            if log
            else None
        ),
    }


@app.get("/health")
async def health():
    with SessionLocal() as session:
        conn = connection_state(session)
    return {"ok": True, "connected": conn["connected"], "mode": "mock" if settings.mock else "live"}


@app.get("/api/dashboard")
async def api_dashboard():
    with SessionLocal() as session:
        return JSONResponse(build_dashboard(session))


@app.get("/api/reels")
async def api_reels(limit: int = 60):
    with SessionLocal() as session:
        return JSONResponse(build_dashboard(session, limit=limit)["reels"])
