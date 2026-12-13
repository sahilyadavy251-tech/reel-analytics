"""One sync = pull profile, media list, per-reel insights, account insights."""
from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .config import settings
from .db import SessionLocal
from .ig_client import IGClient, IGError
from .logging_setup import get_logger
from .models import (Account, AccountDailyMetric, AppState, IGAccount, Media,
                     MediaSnapshot, SyncLog, TokenStore)
from .timeutil import utcnow

log = get_logger(__name__)

SYNC_LOCK = threading.Lock()


def _progress(done: int | None, total: int | None = None, note: str | None = None) -> None:
    """Sync ka progress AppState me - dashboard "12/50 reels" dikha sake.

    Apna session use karte hain taaki main transaction (jo poora sync ek
    saath commit karta hai) kharab na ho.
    """
    try:
        with SessionLocal() as session:
            row = session.get(AppState, "sync_progress") or AppState(key="sync_progress")
            if done is None:
                row.value = None
            else:
                row.value = json.dumps({"done": done, "total": total, "note": note,
                                        "at": utcnow().isoformat(timespec="seconds")})
            session.merge(row)
            session.commit()
    except Exception:  # noqa: BLE001 - progress ek luxury hai, sync iske liye nahi rukna chahiye
        log.debug("Progress write failed", exc_info=True)


def _int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def _float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _keep(new: Any, old: Any) -> Any:
    """Use the fresh value when the API actually sent one.

    ``x or old`` is wrong here: 0 views / 0 saves is real data, not a missing
    value, and it must not be replaced by yesterday's number.
    """
    return old if new is None else new


def _dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def active_account_id(session: Session) -> str | None:
    """UI se chuna hua account, warna .env ka IG_USER_ID."""
    row = session.get(AppState, "active_ig_user_id")
    if row and row.value:
        return row.value
    return settings.ig_user_id or None


def set_active_account(session: Session, account_id: str | None) -> None:
    row = session.get(AppState, "active_ig_user_id") or AppState(key="active_ig_user_id")
    row.value = account_id
    session.merge(row)
    session.commit()


def get_client(session: Session) -> IGClient:
    token = settings.ig_access_token
    stored = session.get(TokenStore, 1)
    if stored and stored.access_token:
        token = stored.access_token
    return IGClient(
        token,
        ig_user_id=active_account_id(session),
        host=settings.ig_host,
        version=settings.ig_api_version,
        app_id=settings.ig_app_id or None,
        app_secret=settings.ig_app_secret or None,
        timeout=settings.ig_timeout,
        max_retries=settings.ig_max_retries,
    )


def maybe_refresh_token(session: Session, client: IGClient) -> str | None:
    """Refresh the long-lived token when it is close to expiry."""
    stored = session.get(TokenStore, 1)
    if not stored or not stored.expires_at:
        return None
    if stored.expires_at - utcnow() > timedelta(days=settings.token_refresh_days):
        return None
    if stored.expires_at <= utcnow():
        log.warning("Stored access token has expired; reconnecting is required")
        return "Access token expired - reconnect the account"

    try:
        token, expires_in = client.refresh_token()
    except IGError as exc:
        log.warning("Token refresh failed: %s", exc)
        return f"Token refresh failed: {exc}"

    stored.access_token = token
    stored.updated_at = utcnow()
    stored.expires_at = utcnow() + timedelta(seconds=expires_in) if expires_in else None
    session.merge(stored)
    session.commit()
    client.access_token = token
    log.info("Access token refreshed, expires %s", stored.expires_at)
    return "Access token refreshed"


def _upsert_media(session: Session, item: dict[str, Any], now: datetime,
                  account_id: str | None = None) -> Media:
    media_id = str(item.get("id"))
    media = session.get(Media, media_id)
    if media is None:
        media = Media(id=media_id, first_seen_at=now)

    if account_id:
        media.account_id = account_id
    media.product_type = (item.get("media_product_type") or media.product_type or "").upper() or None
    media.media_type = item.get("media_type") or media.media_type
    # caption kabhi khaali se overwrite na ho - API kuch calls me field chhod deta hai
    media.caption = _keep(item.get("caption"), media.caption)
    media.permalink = item.get("permalink") or media.permalink
    media.thumbnail_url = item.get("thumbnail_url") or media.thumbnail_url
    media.posted_at = _dt(item.get("timestamp")) or media.posted_at
    media.like_count = _keep(_int(item.get("like_count")), media.like_count)
    media.comments_count = _keep(_int(item.get("comments_count")), media.comments_count)
    media.last_seen_at = now
    return session.merge(media)


def _upsert_snapshot(session: Session, media: Media, insights: dict[str, Any],
                     today: date) -> None:
    snap = session.execute(
        select(MediaSnapshot).where(
            MediaSnapshot.media_id == media.id,
            MediaSnapshot.snapshot_date == today,
        )
    ).scalar_one_or_none()
    if snap is None:
        snap = MediaSnapshot(media_id=media.id, snapshot_date=today)

    snap.views = _keep(_int(insights.get("views")), snap.views)
    snap.reach = _keep(_int(insights.get("reach")), snap.reach)
    snap.likes = _keep(_int(insights.get("likes")), snap.likes)
    snap.comments = _keep(_int(insights.get("comments")), snap.comments)
    snap.shares = _keep(_int(insights.get("shares")), snap.shares)
    snap.saves = _keep(_int(insights.get("saved")), snap.saves)
    snap.total_interactions = _keep(_int(insights.get("total_interactions")), snap.total_interactions)
    snap.avg_watch_time_ms = _keep(_float(insights.get("ig_reels_avg_watch_time")), snap.avg_watch_time_ms)
    snap.total_watch_time_ms = _keep(
        _float(insights.get("ig_reels_video_view_total_time")), snap.total_watch_time_ms
    )
    snap.skip_rate = _keep(_float(insights.get("reels_skip_rate")), snap.skip_rate)
    snap.raw_json = json.dumps(insights, ensure_ascii=False)
    session.merge(snap)


def run_sync(
    session: Session | None = None,
    client: IGClient | None = None,
    max_media: int | None = None,
    wait_for_lock: bool = False,
) -> dict[str, Any]:
    """Pull everything from the API into the local database.

    Returns a summary dict; never raises for API problems (they land in
    ``errors``) so a scheduler run can log and carry on.
    """
    owns_session = session is None
    session = session or SessionLocal()
    max_media = max_media or settings.max_media

    if not SYNC_LOCK.acquire(blocking=wait_for_lock):
        if owns_session:
            session.close()
        return {"ok": False, "media": 0, "reels": 0, "notes": [],
                "errors": ["a sync is already running"]}

    log_row = SyncLog(started_at=utcnow(), status="running", message="")
    session.add(log_row)
    session.commit()

    result: dict[str, Any] = {"ok": False, "media": 0, "reels": 0, "notes": [], "errors": []}
    processed = 0

    try:
        client = client or get_client(session)

        note = maybe_refresh_token(session, client)
        if note:
            result["notes"].append(note)

        profile = client.me()
        account_id = str(profile.get("id") or profile.get("user_id") or settings.ig_user_id or "me")
        account = session.get(Account, account_id) or Account(id=account_id)
        account.username = profile.get("username") or account.username
        account.followers_count = _keep(_int(profile.get("followers_count")), account.followers_count)
        account.media_count = _keep(_int(profile.get("media_count")), account.media_count)
        account.updated_at = utcnow()
        session.merge(account)
        session.commit()

        items = client.list_media(max_items=max_media)
        result["media"] = len(items)
        _progress(0, len(items))
        today = date.today()
        now = utcnow()

        # jo purane rows bina account ke hain, unhe isi account ka maan lete hain
        session.execute(
            update(Media).where(Media.account_id.is_(None)).values(account_id=account_id)
        )
        session.commit()

        for known in client.list_accounts():
            session.merge(
                IGAccount(
                    id=str(known["id"]),
                    username=known.get("username"),
                    last_seen_at=now,
                )
            )
        session.commit()

        # Har reel apne savepoint me: ek reel fail ho to sirf wahi rollback hota
        # hai, aur poora sync ek hi transaction me commit hota hai - isliye
        # dashboard ko kabhi aadha-adhoora data nahi dikhta.
        for item in items:
            try:
                with session.begin_nested():
                    media = _upsert_media(session, item, now, account_id=account_id)
                    if (media.product_type or "") != "REELS":
                        continue

                    # media list me caption na aaye to ek extra call se bhar lete hain
                    if not (media.caption or "").strip():
                        try:
                            details = client.media_details(media.id)
                            if details.get("caption"):
                                media.caption = details["caption"]
                            media.permalink = media.permalink or details.get("permalink")
                            media.thumbnail_url = media.thumbnail_url or details.get("thumbnail_url")
                            session.merge(media)
                        except IGError as exc:
                            log.warning("Caption backfill failed for %s: %s", media.id, exc)
                    insights = client.media_insights(media.id)
                    if not insights:
                        raise IGError("no insights returned")
                    _upsert_snapshot(session, media, insights, today)
                processed += 1
                result["reels"] += 1
                if processed % 5 == 0:
                    _progress(processed, len(items))
            except IGError as exc:
                log.warning("Reel %s skipped: %s", item.get("id"), exc)
                result["errors"].append(f"reel {item.get('id')}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001 - one bad reel must not kill the sync
                log.exception("Reel %s failed", item.get("id"))
                result["errors"].append(f"reel {item.get('id')}: {type(exc).__name__}: {exc}")
                continue
        session.commit()

        try:
            account_ins = client.account_insights()
            if account_ins:
                row = (
                    session.get(AccountDailyMetric, (account_id, today))
                    or AccountDailyMetric(account_id=account_id, date=today)
                )
                for key, attr in (
                    ("views", "views"),
                    ("reach", "reach"),
                    ("profile_views", "profile_views"),
                    ("follower_count", "follower_count"),
                ):
                    value = _int(account_ins.get(key))
                    if value is not None:
                        setattr(row, attr, value)
                row.updated_at = utcnow()
                session.merge(row)
                session.commit()
        except IGError as exc:
            session.rollback()
            result["errors"].append(f"account insights: {exc}")

        result["ok"] = True
        log_row.status = "ok"
        log_row.message = "; ".join(result["notes"] + result["errors"][:5]) or "sync complete"

    except IGError as exc:
        session.rollback()
        log_row.status = "error"
        log_row.message = f"Instagram API error: {exc}"
        result["errors"].append(str(exc))
        log.error("Sync failed: %s", exc)
    except Exception as exc:  # noqa: BLE001 - surface anything unexpected in the UI
        session.rollback()
        log_row.status = "error"
        log_row.message = f"{type(exc).__name__}: {exc}"
        result["errors"].append(str(exc))
        log.exception("Sync crashed")
    finally:
        try:
            log_row.finished_at = utcnow()
            log_row.reels_synced = result["reels"]
            session.merge(log_row)
            session.commit()
        except Exception:  # noqa: BLE001 - the log write must not mask the real error
            session.rollback()
            log.exception("Could not write the sync log")
        if owns_session:
            session.close()
        SYNC_LOCK.release()
        _progress(None)

    log.info("Sync finished ok=%s reels=%s errors=%s", result["ok"], result["reels"],
             len(result["errors"]))
    return result


if __name__ == "__main__":  # python -m app.sync
    from .db import init_db

    init_db()
    print(json.dumps(run_sync(wait_for_lock=True), indent=2, ensure_ascii=False))
