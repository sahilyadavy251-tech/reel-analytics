"""FastAPI app: connect button, dashboard, daily sync endpoints."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy import select

from . import oauth
from .analytics import build_dashboard
from .config import settings
from .db import SessionLocal, healthcheck, init_db
from .engage import handle_webhook_event, set_hidden, reply_to_comment
from .ig_client import IGError
from .logging_setup import get_logger, setup_logging
from .mock import seed_mock
from .models import (Account, AppState, AutomationLog, AutomationRule, IGAccount,
                     IGComment, Media, SyncLog, TokenStore, WebhookEvent)
from .sync import active_account_id, run_sync, set_active_account
from . import __version__
from .timeutil import utcnow

BASE_DIR = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))

log = get_logger(__name__)

# Paths that must work without a password: the Render healthcheck and the
# GitHub Actions keep-alive ping both hit /health.
PUBLIC_PATHS = {"/health", "/favicon.ico", "/webhooks/instagram"}

# A sync that has been "running" for longer than this is treated as dead
# (process killed, redeploy) instead of blocking every future sync.
STALE_SYNC_SECONDS = 10 * 60
SYNC_STATE_KEY = "sync_state"

# Double-submit CSRF: the token lives in a cookie and in a hidden form field.
CSRF_COOKIE = "ra_csrf"
CSRF_FIELD = "csrf"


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
    """Runs inside the in-process scheduler; a failure must never kill it."""
    try:
        with SessionLocal() as session:
            if settings.mock:
                seed_mock(session, reset=False)
            else:
                result = run_sync(session, wait_for_lock=True)
                log.info("Scheduled sync: ok=%s reels=%s", result["ok"], result["reels"])
    except Exception:  # noqa: BLE001 - scheduler thread must survive
        log.exception("Scheduled sync failed")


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
    """Cron auth. Refuses to run on the default placeholder secret."""
    if not settings.sync_secret or settings.sync_secret == "change-me-please":
        return False
    supplied = request.headers.get("x-sync-token") or request.query_params.get("token") or ""
    return bool(supplied) and secrets.compare_digest(supplied, settings.sync_secret)


# --------------------------------------------------------------- sync runner
# Sync me har reel ka API call hota hai, isliye ise background me chalate hain:
# button turant response deta hai, data 1-2 minute me banta hai.
# State is kept in the database, not in memory, so a redeploy or a second
# process does not lose track of a running sync.
_sync_guard = threading.Lock()
# Ye flag sirf is process ke liye hai: thread zinda hai ya nahi. DB ka flag
# akela bharosemand nahi tha (process marne par "running" pada reh jata tha).
_worker_alive = {"value": False}


def _read_sync_state() -> dict:
    try:
        with SessionLocal() as session:
            row = session.get(AppState, SYNC_STATE_KEY)
            if row and row.value:
                return json.loads(row.value)
    except Exception:  # noqa: BLE001 - a broken state row must not break the page
        log.exception("Could not read sync state")
    return {"running": False, "started_at": None, "last": None}


def _write_sync_state(state: dict) -> None:
    try:
        with SessionLocal() as session:
            row = session.get(AppState, SYNC_STATE_KEY) or AppState(key=SYNC_STATE_KEY)
            row.value = json.dumps(state, ensure_ascii=False, default=str)
            session.merge(row)
            session.commit()
    except Exception:  # noqa: BLE001
        log.exception("Could not persist sync state")


def _sync_progress() -> dict | None:
    """{done, total} jab sync chal raha ho, warna None."""
    try:
        with SessionLocal() as session:
            row = session.get(AppState, "sync_progress")
            if row and row.value:
                return json.loads(row.value)
    except Exception:  # noqa: BLE001
        pass
    return None


def sync_running() -> bool:
    state = _read_sync_state()
    if not state.get("running"):
        return False
    if not _worker_alive["value"]:
        # Is process me koi sync thread nahi chal raha - flag jhooth bol raha hai
        state["running"] = False
        _write_sync_state(state)
        log.info("Sync flag cleared: no worker thread in this process")
        return False
    started = state.get("started_at")
    if not started:
        return True
    try:
        age = (utcnow() - datetime.fromisoformat(started)).total_seconds()
    except ValueError:
        return True
    if age > STALE_SYNC_SECONDS:
        log.warning("Clearing stale sync flag (started %s)", started)
        state["running"] = False
        _write_sync_state(state)
        return False
    return True


def _sync_worker() -> None:
    result: dict
    try:
        with SessionLocal() as session:
            result = seed_mock(session, reset=False) if settings.mock else run_sync(session)
    except Exception as exc:  # noqa: BLE001 - worker thread must never die silently
        log.exception("Background sync crashed")
        result = {"ok": False, "errors": [f"{type(exc).__name__}: {exc}"]}
    finally:
        _worker_alive["value"] = False
        state = _read_sync_state()
        state["running"] = False
        state["last"] = result
        _write_sync_state(state)


def start_sync() -> bool:
    """Returns False if a sync is already running."""
    with _sync_guard:
        if sync_running():
            return False
        _write_sync_state(
            {"running": True, "started_at": utcnow().isoformat(timespec="seconds"),
             "last": _read_sync_state().get("last")}
        )
    _worker_alive["value"] = True
    threading.Thread(target=_sync_worker, daemon=True, name="sync-worker").start()
    return True


# ------------------------------------------------------------------ lifespan
@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    for warning in settings.warnings():
        log.warning("CONFIG: %s", warning)
    init_db()
    log.info("Database ready (%s)", "sqlite" if settings.uses_sqlite else "postgres")

    # Sync thread isi process me chalta hai. Naya process = purana thread gaya,
    # isliye "running" flag jhooth hai - saaf kar dete hain.
    try:
        state = _read_sync_state()
        if state.get("running"):
            state["running"] = False
            _write_sync_state(state)
            log.info("Cleared a stale sync flag left by the previous process")
    except Exception:  # noqa: BLE001
        log.exception("Could not reset sync state at startup")

    # Jo sync log "running" par atka hai (process beech me mar gaya) use band karo,
    # warna dashboard hamesha "running" dikhata rehta hai.
    try:
        with SessionLocal() as session:
            stuck = session.execute(
                select(SyncLog).where(SyncLog.status == "running")
            ).scalars().all()
            for row in stuck:
                row.status = "error"
                row.message = "Sync beech me ruk gaya (process restart) — dobara chalayein"
                row.finished_at = row.finished_at or utcnow()
                session.merge(row)
            if stuck:
                session.commit()
                log.info("Closed %s interrupted sync log(s)", len(stuck))
    except Exception:  # noqa: BLE001
        log.exception("Could not close interrupted sync logs")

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
                coalesce=True,
                max_instances=1,
            )
            if settings.engage_enabled:
                scheduler.add_job(drain_events, "interval", minutes=5, id="drain-events",
                                  replace_existing=True, coalesce=True, max_instances=1)
                scheduler.add_job(purge_old_comments, "cron", hour=3, minute=30,
                                  id="purge-comments", replace_existing=True,
                                  coalesce=True, max_instances=1)
            scheduler.start()
            log.info("Scheduler on: daily sync at %02d:15 %s", settings.sync_hour, settings.sync_tz)
        except Exception:  # noqa: BLE001
            scheduler = None
            log.exception("Scheduler could not start")

    yield

    if scheduler:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Reel Analytics", lifespan=lifespan, docs_url=None, redoc_url=None)

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' https: data:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
}


def _password_ok(request: Request) -> bool:
    header = request.headers.get("authorization", "")
    if not header.startswith("Basic "):
        return False
    try:
        decoded = base64.b64decode(header[6:]).decode()
        _, _, password = decoded.partition(":")
    except Exception:  # noqa: BLE001 - malformed header means "not authenticated"
        return False
    return secrets.compare_digest(password, settings.dashboard_password)


def _csrf_token(request: Request) -> str:
    """Token for this browser: reused from the cookie, or freshly minted."""
    return request.cookies.get(CSRF_COOKIE) or secrets.token_urlsafe(24)


def _csrf_ok(request: Request, submitted: str | None) -> bool:
    """Double-submit check: the form field must match the cookie.

    An Origin/Referer comparison was tried first and blocked real users on
    mobile in-app browsers, which send Origin: null. A token works everywhere
    and still stops a cross-site form post, because the attacker cannot read
    the cookie.
    """
    expected = request.cookies.get(CSRF_COOKIE)
    return bool(expected and submitted) and secrets.compare_digest(expected, submitted)


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path

    if path not in PUBLIC_PATHS:
        if path == "/sync" and _sync_token_ok(request):
            pass
        elif settings.dashboard_password:
            if not _password_ok(request):
                return Response(
                    "Login required",
                    status_code=401,
                    headers={"WWW-Authenticate": 'Basic realm="reel-analytics"'},
                )
        elif settings.auth_disabled:
            pass
        else:
            # Fail closed: an open dashboard exposes a private account's data.
            return Response(
                "DASHBOARD_PASSWORD is not set. Add it in the Render environment "
                "(or set DASHBOARD_AUTH_DISABLED=1 for local development only).",
                status_code=503,
                media_type="text/plain",
            )

    response = await call_next(request)
    for key, value in SECURITY_HEADERS.items():
        response.headers.setdefault(key, value)
    return response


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
        comments = [
            {
                "id": c.id,
                "author": c.author,
                "text": c.text,
                "created_at": c.created_at.isoformat(timespec="minutes") if c.created_at else None,
                "hidden": bool(c.hidden),
                "replied": bool(c.replied_at),
                "dm_sent": bool(c.dm_sent_at),
                "media_id": c.media_id,
            }
            for c in session.execute(
                select(IGComment).order_by(IGComment.created_at.desc().nullslast()).limit(12)
            ).scalars().all()
        ]
        rules = [
            {
                "id": r.id,
                "keyword": r.keyword,
                "match_type": r.match_type,
                "public_reply": r.public_reply,
                "dm_text": r.dm_text,
                "hide_comment": bool(r.hide_comment),
                "enabled": bool(r.enabled),
                "hits": r.hits or 0,
            }
            for r in session.execute(
                select(AutomationRule).order_by(AutomationRule.id.desc())
            ).scalars().all()
        ]

    csrf = _csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "d": data,
            "conn": conn,
            "connected_flag": bool(connected),
            "syncing": sync_running(),
            "sync_progress": _sync_progress(),
            "error": (error or "")[:300] or None,
            "redirect_uri": _redirect_uri(request),
            "accounts": accounts,
            "active_id": active,
            "csrf": csrf,
            "comments": comments,
            "rules": rules,
            "engage": settings.engage_enabled,
            "automation": settings.automation_enabled,
            "webhook_ready": bool(settings.ig_webhook_verify_token),
            # APK apne UA me "ReelAnalyticsApp" bhejta hai - sirf wahan app
            # shell (bottom tabs) dikhta hai, browser par normal layout.
            "is_app": "ReelAnalyticsApp" in (request.headers.get("user-agent") or ""),
        },
    )
    if not request.cookies.get(CSRF_COOKIE):
        response.set_cookie(
            CSRF_COOKIE, csrf, max_age=7 * 24 * 3600,
            httponly=True, samesite="lax", secure=settings.cookie_secure,
        )
    return response


def _redirect_uri(request: Request) -> str:
    if settings.public_base_url:
        return settings.public_base_url.rstrip("/") + "/callback"
    return str(request.base_url).rstrip("/") + "/callback"


@app.get("/connect")
async def connect(request: Request):
    """The button on the page lands here -> Instagram's permission screen."""
    state = secrets.token_urlsafe(24)
    try:
        url = oauth.authorize_url(_redirect_uri(request), state=state)
    except IGError as exc:
        return RedirectResponse(f"/?error={str(exc)}", status_code=303)

    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        "ig_oauth_state",
        state,
        max_age=600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )
    return response


@app.get("/callback")
async def callback(request: Request, code: str | None = None, state: str | None = None,
                   error: str | None = None, error_description: str | None = None):
    """Instagram sends the user back here with ?code=..."""
    if error:
        return RedirectResponse(f"/?error={error_description or error}", status_code=303)
    if not code:
        return RedirectResponse("/?error=Authorization%20code%20missing", status_code=303)

    expected = request.cookies.get("ig_oauth_state")
    if not expected or not state or not secrets.compare_digest(expected, state):
        log.warning("OAuth state mismatch (cookie=%s, query=%s)", bool(expected), bool(state))
        return RedirectResponse("/?error=State%20mismatch%2C%20dobara%20try%20karein", status_code=303)

    try:
        tokens = oauth.exchange_code(code, _redirect_uri(request))
    except Exception as exc:  # noqa: BLE001 - show the real reason to the user
        log.error("OAuth exchange failed: %s", exc)
        return RedirectResponse(f"/?error={str(exc)[:180]}", status_code=303)

    with SessionLocal() as session:
        row = session.get(TokenStore, 1) or TokenStore(id=1)
        row.access_token = tokens["access_token"]
        row.ig_user_id = tokens.get("ig_user_id") or None
        row.expires_at = oauth.expiry_from(tokens.get("expires_in"))
        row.updated_at = utcnow()
        session.merge(row)
        session.commit()

        if tokens.get("ig_user_id"):
            session.merge(
                Account(id=str(tokens["ig_user_id"]), username=tokens.get("username"),
                        updated_at=utcnow())
            )
            session.commit()
            if not active_account_id(session):
                set_active_account(session, str(tokens["ig_user_id"]))

    if tokens.get("ig_user_id") and not settings.ig_user_id:
        settings.ig_user_id = tokens["ig_user_id"]

    # pehla sync background me chalta hai, warna callback page hang ho jata hai
    start_sync()

    response = RedirectResponse("/?connected=1", status_code=303)
    response.delete_cookie("ig_oauth_state")
    return response


@app.post("/account")
async def switch_account(request: Request):
    """Dashboard ke dropdown se doosra Instagram account chunna."""
    form = await request.form()
    if not _csrf_ok(request, form.get(CSRF_FIELD)):
        return JSONResponse({"error": "csrf token missing or invalid"}, status_code=403)
    new_id = (form.get("ig_account_id") or "").strip()
    if not new_id:
        return RedirectResponse("/", status_code=303)

    with SessionLocal() as session:
        known = session.get(IGAccount, new_id) or session.get(Account, new_id)
        if known is None:
            log.warning("Account switch refused for unknown id %s", new_id)
            return RedirectResponse("/?error=Ye%20account%20known%20nahi%20hai", status_code=303)
        set_active_account(session, new_id)

    start_sync()  # naye account ka data turant khinchne lagta hai
    return RedirectResponse("/?syncing=1", status_code=303)


@app.post("/disconnect")
async def disconnect(request: Request):
    form = await request.form()
    if not _csrf_ok(request, form.get(CSRF_FIELD)):
        return JSONResponse({"error": "csrf token missing or invalid"}, status_code=403)
    with SessionLocal() as session:
        row = session.get(TokenStore, 1)
        if row:
            session.delete(row)
            session.commit()
        set_active_account(session, None)
    log.info("Account disconnected by the user")
    return RedirectResponse("/", status_code=303)


@app.post("/sync")
async def sync_post(request: Request):
    if not _sync_token_ok(request):
        form = await request.form()
        if not _csrf_ok(request, form.get(CSRF_FIELD)):
            return JSONResponse({"error": "csrf token missing or invalid"}, status_code=403)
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
        log_row = (
            session.execute(select(SyncLog).order_by(SyncLog.id.desc()).limit(1))
            .scalars()
            .first()
        )
        accounts = session.execute(select(IGAccount)).scalars().all()
    state = _read_sync_state()
    return {
        "running": sync_running(),
        "started_at": state.get("started_at"),
        "last_result": state.get("last"),
        "connected": conn["connected"],
        "active_account": active,
        "known_accounts": [{"id": a.id, "username": a.username} for a in accounts],
        "last_sync_db": (
            {
                "at": log_row.finished_at.isoformat() if log_row.finished_at else None,
                "status": log_row.status,
                "message": log_row.message,
                "reels": log_row.reels_synced,
            }
            if log_row
            else None
        ),
    }


@app.api_route("/health", methods=["GET", "HEAD"])
async def health():
    db_ok = healthcheck()
    try:
        with SessionLocal() as session:
            connected = connection_state(session)["connected"]
    except Exception:  # noqa: BLE001 - health must answer even with a broken DB
        connected = False
    return {
        "ok": db_ok,
        "db": "ok" if db_ok else "error",
        "connected": connected,
        "mode": "mock" if settings.mock else "live",
        "version": __version__,
    }


# ------------------------------------------------------- comments & webhooks
@app.get("/webhooks/instagram")
async def webhook_verify(request: Request):
    """Meta ka verification handshake: hub.challenge wapas chahiye."""
    params = request.query_params
    if not settings.ig_webhook_verify_token:
        return Response("verify token not configured", status_code=503)
    if (params.get("hub.mode") == "subscribe"
            and secrets.compare_digest(params.get("hub.verify_token", ""),
                                       settings.ig_webhook_verify_token)):
        log.info("Instagram webhook verified")
        return Response(params.get("hub.challenge", ""), media_type="text/plain")
    log.warning("Webhook verification failed (token mismatch)")
    return Response("forbidden", status_code=403)


def _signature_ok(raw: bytes, header: str | None) -> bool:
    """X-Hub-Signature-256 = sha256=<hmac of the raw body with the app secret>."""
    if not header or not header.startswith("sha256=") or not settings.ig_app_secret:
        return False
    expected = hmac.new(settings.ig_app_secret.encode(), raw, hashlib.sha256).hexdigest()
    return secrets.compare_digest(header.split("=", 1)[1], expected)


@app.post("/webhooks/instagram")
async def webhook_receive(request: Request):
    """Meta events: comments (aur aage messages). 200 turant, kaam background me."""
    raw = await request.body()
    if not _signature_ok(raw, request.headers.get("x-hub-signature-256")):
        log.warning("Webhook rejected: bad signature")
        return Response("bad signature", status_code=403)

    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        return Response("bad json", status_code=400)

    # Event pehle database me (idempotent), phir process. Render ka free
    # instance beech me so sakta hai - thread mar jaye to bhi event bacha
    # rehta hai aur agla drain use uthata hai.
    queued = 0
    with SessionLocal() as session:
        for entry in payload.get("entry") or []:
            for change in entry.get("changes") or []:
                value = change.get("value") or {}
                ident = value.get("id") or value.get("comment_id") or value.get("mid")
                field = change.get("field") or "unknown"
                key = f"{field}:{ident}" if ident else f"{field}:{hashlib.sha1(json.dumps(value, sort_keys=True).encode()).hexdigest()}"
                session.add(
                    WebhookEvent(
                        event_key=key,
                        field=field,
                        payload=json.dumps(change, ensure_ascii=False),
                        status="pending",
                        attempts=0,
                        received_at=utcnow(),
                    )
                )
                try:
                    session.commit()
                    queued += 1
                except Exception:  # noqa: BLE001 - duplicate event_key = already seen
                    session.rollback()
                    log.info("Duplicate webhook event ignored: %s", key)

    if queued:
        threading.Thread(target=drain_events, daemon=True, name="webhook-worker").start()
    return JSONResponse({"received": queued})


def drain_events(limit: int = 25) -> int:
    """Pending webhook events ko process karo. Cron bhi isi ko hit karta hai."""
    processed = 0
    with SessionLocal() as session:
        rows = session.execute(
            select(WebhookEvent)
            .where(WebhookEvent.status == "pending")
            .order_by(WebhookEvent.id)
            .limit(limit)
        ).scalars().all()
        for row in rows:
            row.attempts = (row.attempts or 0) + 1
            try:
                change = json.loads(row.payload or "{}")
                handle_webhook_event(session, change)
                row.status = "done"
                row.processed_at = utcnow()
            except Exception as exc:  # noqa: BLE001 - ek event fail ho to baaki chalein
                session.rollback()
                row = session.merge(row)
                row.status = "error" if (row.attempts or 0) >= 3 else "pending"
                row.detail = f"{type(exc).__name__}: {exc}"[:500]
                log.exception("Webhook event %s failed", row.event_key)
            session.merge(row)
            session.commit()
            processed += 1
    if processed:
        log.info("Drained %s webhook event(s)", processed)
    return processed


@app.post("/tasks/drain")
async def tasks_drain(request: Request):
    """Cron ke liye: agar thread mar gaya ho to bache hue events yahan se chalte hain."""
    if not _sync_token_ok(request):
        return JSONResponse({"error": "token required"}, status_code=403)
    return JSONResponse({"processed": drain_events(limit=50)})


@app.post("/tasks/purge")
async def tasks_purge(request: Request):
    """Meta Platform Terms: comment data sirf zaroorat tak rakho."""
    if not _sync_token_ok(request):
        return JSONResponse({"error": "token required"}, status_code=403)
    return JSONResponse({"deleted": purge_old_comments()})


def purge_old_comments() -> int:
    from datetime import timedelta

    from sqlalchemy import delete

    cutoff = utcnow() - timedelta(days=max(1, settings.comment_retention_days))
    with SessionLocal() as session:
        result = session.execute(
            delete(IGComment).where(IGComment.created_at.is_not(None),
                                    IGComment.created_at < cutoff)
        )
        session.execute(delete(WebhookEvent).where(WebhookEvent.received_at.is_not(None),
                                                  WebhookEvent.received_at < cutoff))
        session.commit()
    deleted = result.rowcount or 0
    if deleted:
        log.info("Purged %s old comments", deleted)
    return deleted


@app.get("/api/comments")
async def api_comments(limit: int = 30):
    limit = max(1, min(limit, 100))
    with SessionLocal() as session:
        rows = session.execute(
            select(IGComment).order_by(IGComment.created_at.desc().nullslast()).limit(limit)
        ).scalars().all()
    return JSONResponse([
        {
            "id": c.id,
            "media_id": c.media_id,
            "author": c.author,
            "text": c.text,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "hidden": bool(c.hidden),
            "replied_at": c.replied_at.isoformat() if c.replied_at else None,
            "dm_sent_at": c.dm_sent_at.isoformat() if c.dm_sent_at else None,
            "rule_id": c.rule_id,
        }
        for c in rows
    ])


@app.post("/comments/{comment_id}/reply")
async def comment_reply(comment_id: str, request: Request):
    form = await request.form()
    if not _csrf_ok(request, form.get(CSRF_FIELD)):
        return JSONResponse({"error": "csrf token missing or invalid"}, status_code=403)
    text = (form.get("text") or "").strip()[:2200]
    if not text:
        return RedirectResponse("/?error=Reply%20khaali%20hai", status_code=303)

    with SessionLocal() as session:
        comment = session.get(IGComment, comment_id)
        if comment is None:
            return RedirectResponse("/?error=Comment%20nahi%20mila", status_code=303)
        try:
            from .sync import get_client

            reply_to_comment(get_client(session), comment_id, text)
        except Exception as exc:  # noqa: BLE001 - reason dikhado
            log.warning("Comment reply failed: %s", exc)
            return RedirectResponse(f"/?error={str(exc)[:150]}", status_code=303)
        comment.reply_text = text
        comment.replied_at = utcnow()
        session.merge(comment)
        session.commit()
    return RedirectResponse("/#comments", status_code=303)


@app.post("/comments/{comment_id}/hide")
async def comment_hide(comment_id: str, request: Request):
    form = await request.form()
    if not _csrf_ok(request, form.get(CSRF_FIELD)):
        return JSONResponse({"error": "csrf token missing or invalid"}, status_code=403)
    with SessionLocal() as session:
        comment = session.get(IGComment, comment_id)
        if comment is None:
            return RedirectResponse("/?error=Comment%20nahi%20mila", status_code=303)
        target = not bool(comment.hidden)
        try:
            from .sync import get_client

            set_hidden(get_client(session), comment_id, target)
        except Exception as exc:  # noqa: BLE001
            log.warning("Comment hide failed: %s", exc)
            return RedirectResponse(f"/?error={str(exc)[:150]}", status_code=303)
        comment.hidden = target
        session.merge(comment)
        session.commit()
    return RedirectResponse("/#comments", status_code=303)


@app.post("/rules")
async def rule_create(request: Request):
    form = await request.form()
    if not _csrf_ok(request, form.get(CSRF_FIELD)):
        return JSONResponse({"error": "csrf token missing or invalid"}, status_code=403)
    keyword = (form.get("keyword") or "").strip()[:120]
    if not keyword:
        return RedirectResponse("/?error=Keyword%20khaali%20hai", status_code=303)
    with SessionLocal() as session:
        session.add(
            AutomationRule(
                keyword=keyword,
                match_type=(form.get("match_type") or "contains"),
                public_reply=(form.get("public_reply") or "").strip() or None,
                dm_text=(form.get("dm_text") or "").strip() or None,
                hide_comment=bool(form.get("hide_comment")),
                enabled=True,
                hits=0,
                created_at=utcnow(),
            )
        )
        session.commit()
    return RedirectResponse("/#comments", status_code=303)


@app.post("/rules/{rule_id}/toggle")
async def rule_toggle(rule_id: int, request: Request):
    form = await request.form()
    if not _csrf_ok(request, form.get(CSRF_FIELD)):
        return JSONResponse({"error": "csrf token missing or invalid"}, status_code=403)
    with SessionLocal() as session:
        rule = session.get(AutomationRule, rule_id)
        if rule:
            rule.enabled = not bool(rule.enabled)
            session.merge(rule)
            session.commit()
    return RedirectResponse("/#comments", status_code=303)


@app.post("/rules/{rule_id}/delete")
async def rule_delete(rule_id: int, request: Request):
    form = await request.form()
    if not _csrf_ok(request, form.get(CSRF_FIELD)):
        return JSONResponse({"error": "csrf token missing or invalid"}, status_code=403)
    with SessionLocal() as session:
        rule = session.get(AutomationRule, rule_id)
        if rule:
            session.delete(rule)
            session.commit()
    return RedirectResponse("/#comments", status_code=303)


@app.get("/api/automation")
async def api_automation(limit: int = 50):
    with SessionLocal() as session:
        rows = session.execute(
            select(AutomationLog).order_by(AutomationLog.id.desc()).limit(limit)
        ).scalars().all()
    return JSONResponse([
        {
            "rule_id": r.rule_id,
            "comment_id": r.comment_id,
            "action": r.action,
            "status": r.status,
            "detail": r.detail,
            "at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in rows
    ])


@app.get("/api/dashboard")
async def api_dashboard():
    with SessionLocal() as session:
        return JSONResponse(build_dashboard(session, account_id=active_account_id(session)))


@app.get("/api/reels")
async def api_reels(limit: int = 60):
    limit = max(1, min(limit, 500))
    with SessionLocal() as session:
        data = build_dashboard(session, limit=limit, account_id=active_account_id(session))
    return JSONResponse(data["reels"])
