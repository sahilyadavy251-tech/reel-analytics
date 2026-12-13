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
from .models import (Account, AccountDailyMetric, AppState, IGAccount, Media,
                     MediaSnapshot, SyncLog, TokenStore)

SYNC_LOCK = threading.Lock()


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
    )


def maybe_refresh_token(session: Session, client: IGClient) -> str | None:
    """Refresh the long-lived token when it is close to expiry."""
    stored = session.get(TokenStore, 1)
    if not stored or not stored.expires_at:
        return None
    if stored.expires_at - datetime.utcnow() > timedelta(days=settings.token_refresh_days):
        return None
    try:
        token, expires_in = client.refresh_token()
    except IGError as exc:
        return f"Token refresh failed: {exc}"

    stored.access_token = token
    stored.updated_at = datetime.utcnow()
    stored.expires_at = (
        datetime.utcnow() + timedelta(seconds=expires_in) if expires_in else None
    )
    session.merge(stored)
    session.commit()
    client.access_token = token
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
    media.caption = item.get("caption") or ""
    media.permalink = item.get("permalink") or media.permalink
    media.thumbnail_url = item.get("thumbnail_url") or media.thumbnail_url
    media.posted_at = _dt(item.get("timestamp")) or media.posted_at
    media.like_count = _int(item.get("like_count"))
    media.comments_count = _int(item.get("comments_count"))
    media.last_seen_at = now
    return session.merge(media)


def run_sync(
    session: Session | None = None,
    client: IGClient | None = None,
    max_media: int | None = None,
) -> dict[str, Any]:
    """Pull everything from the API into the local database."""
    owns_session = session is None
    session = session or SessionLocal()
    max_media = max_media or settings.max_media

    log = SyncLog(started_at=datetime.utcnow(), status="running", message="")
    session.add(log)
    session.commit()

    result: dict[str, Any] = {"ok": False, "media": 0, "reels": 0, "notes": [], "errors": []}

    with SYNC_LOCK:
        try:
            client = client or get_client(session)

            note = maybe_refresh_token(session, client)
            if note:
                result["notes"].append(note)

            profile = client.me()
            account_id = str(profile.get("id") or profile.get("user_id") or settings.ig_user_id or "me")
            account = session.get(Account, account_id) or Account(id=account_id)
            account.username = profile.get("username") or account.username
            account.followers_count = _int(profile.get("followers_count")) or account.followers_count
            account.media_count = _int(profile.get("media_count")) or account.media_count
            account.updated_at = datetime.utcnow()
            session.merge(account)
            session.commit()

            items = client.list_media(max_items=max_media)
            result["media"] = len(items)
            today = date.today()
            now = datetime.utcnow()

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

            for item in items:
                media = _upsert_media(session, item, now, account_id=account_id)
                session.commit()

                if (media.product_type or "") != "REELS":
                    continue

                try:
                    insights = client.media_insights(media.id)
                except IGError as exc:
                    result["errors"].append(f"reel {media.id}: {exc}")
                    continue

                snap = session.execute(
                    select(MediaSnapshot).where(
                        MediaSnapshot.media_id == media.id,
                        MediaSnapshot.snapshot_date == today,
                    )
                ).scalar_one_or_none()
                if snap is None:
                    snap = MediaSnapshot(media_id=media.id, snapshot_date=today)

                snap.views = _int(insights.get("views")) or snap.views
                snap.reach = _int(insights.get("reach")) or snap.reach
                snap.likes = _int(insights.get("likes"))
                snap.comments = _int(insights.get("comments"))
                snap.shares = _int(insights.get("shares"))
                snap.saves = _int(insights.get("saved"))
                snap.total_interactions = _int(insights.get("total_interactions"))
                snap.avg_watch_time_ms = _float(insights.get("ig_reels_avg_watch_time"))
                snap.total_watch_time_ms = _float(insights.get("ig_reels_video_view_total_time"))
                snap.skip_rate = _float(insights.get("reels_skip_rate"))
                snap.raw_json = json.dumps(insights, ensure_ascii=False)
                session.merge(snap)
                session.commit()
                result["reels"] += 1

            try:
                account_ins = client.account_insights()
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
                row.updated_at = datetime.utcnow()
                session.merge(row)
                session.commit()
            except IGError as exc:
                result["errors"].append(f"account insights: {exc}")

            result["ok"] = True
            log.status = "ok"
            log.message = "; ".join(result["notes"] + result["errors"][:5]) or "sync complete"

        except IGError as exc:
            log.status = "error"
            log.message = f"Instagram API error: {exc}"
            result["errors"].append(str(exc))
        except Exception as exc:  # noqa: BLE001 - surface anything unexpected in the UI
            log.status = "error"
            log.message = f"{type(exc).__name__}: {exc}"
            result["errors"].append(str(exc))
        finally:
            log.finished_at = datetime.utcnow()
            log.reels_synced = result["reels"]
            session.merge(log)
            session.commit()
            if owns_session:
                session.close()

    return result


if __name__ == "__main__":  # python -m app.sync
    from .db import init_db

    init_db()
    print(json.dumps(run_sync(), indent=2, ensure_ascii=False))
