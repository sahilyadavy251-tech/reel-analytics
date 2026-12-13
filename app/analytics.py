"""All the comparison logic.

The API gives raw counters. Everything a paid tool shows on top of that -
"this reel did 2.3x your median", "top 10% of your reels", skip-rate vs watch
time quadrants, best posting day - is computed here, from your own history.
"""
from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Account, AccountDailyMetric, Media, MediaSnapshot, SyncLog


def _num(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    v = _num(value)
    return None if v is None else int(round(v))


def _pct(part: float | None, whole: float | None) -> float | None:
    if not part or not whole:
        return None
    return round(part / whole * 100, 2)


def _short(text: str | None, n: int = 70) -> str:
    text = (text or "").replace("\n", " ").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def load_reels(session: Session, limit: int = 60, account_id: str | None = None) -> list[dict[str, Any]]:
    """Newest reels with their latest snapshot."""
    stmt = select(Media).where(Media.product_type == "REELS")
    if account_id:
        stmt = stmt.where(Media.account_id == account_id)
    media_rows = (
        session.execute(
            stmt
            .order_by(Media.posted_at.desc().nullslast())
            .limit(limit)
        )
        .scalars()
        .all()
    )

    rows: list[dict[str, Any]] = []
    for media in media_rows:
        snap = (
            session.execute(
                select(MediaSnapshot)
                .where(MediaSnapshot.media_id == media.id)
                .order_by(MediaSnapshot.snapshot_date.desc())
                .limit(1)
            )
            .scalars()
            .first()
        )

        views = _int(snap.views) if snap else None
        reach = _int(snap.reach) if snap else None
        likes = _int(snap.likes) if snap else _int(media.like_count)
        comments = _int(snap.comments) if snap else _int(media.comments_count)
        shares = _int(snap.shares) if snap else None
        saves = _int(snap.saves) if snap else None
        watch_ms = _num(snap.avg_watch_time_ms) if snap else None
        skip = _num(snap.skip_rate) if snap else None

        engagement = sum(v for v in (likes, comments, saves, shares) if v)

        rows.append(
            {
                "id": media.id,
                "caption": media.caption or "",
                "short_caption": _short(media.caption) or "(no caption)",
                "permalink": media.permalink or "",
                "thumbnail": media.thumbnail_url or "",
                "posted_at": media.posted_at.isoformat() if media.posted_at else None,
                "posted_label": media.posted_at.strftime("%d %b %Y") if media.posted_at else "—",
                "posted_weekday": media.posted_at.strftime("%a") if media.posted_at else None,
                "posted_hour": media.posted_at.hour if media.posted_at else None,
                "views": views,
                "reach": reach,
                "likes": likes,
                "comments": comments,
                "shares": shares,
                "saves": saves,
                "engagement": engagement,
                "eng_rate": _pct(engagement, reach),
                "save_rate": _pct(saves, reach),
                "share_rate": _pct(shares, reach),
                "watch_s": round(watch_ms / 1000, 1) if watch_ms else None,
                "skip_rate": round(skip, 1) if skip is not None else None,
                "snapshot_date": snap.snapshot_date.isoformat() if snap else None,
                "has_data": views is not None,
            }
        )
    return rows


def _decorate(rows: list[dict[str, Any]], followers: int | None) -> dict[str, Any]:
    """Adds median / percentile / verdict comparisons to every reel."""
    views = [r["views"] for r in rows if r["views"]]
    median_views = int(statistics.median(views)) if views else 0
    median_skip = statistics.median([r["skip_rate"] for r in rows if r["skip_rate"] is not None]) if rows else None
    median_watch = statistics.median([r["watch_s"] for r in rows if r["watch_s"]]) if rows else None

    ordered = sorted(views)
    for row in rows:
        v = row["views"]
        if v is None or not ordered:
            row["vs_median"] = None
            row["percentile"] = None
            row["verdict"] = "no-data"
        else:
            row["vs_median"] = round((v / median_views - 1) * 100, 1) if median_views else None
            below = sum(1 for x in ordered if x < v)
            row["percentile"] = int(round(below / len(ordered) * 100))
            if median_views and v >= median_views * 1.5:
                row["verdict"] = "outlier"
            elif median_views and v >= median_views * 1.15:
                row["verdict"] = "strong"
            elif median_views and v < median_views * 0.7:
                row["verdict"] = "weak"
            else:
                row["verdict"] = "normal"
        row["reach_pct_followers"] = _pct(row["reach"], followers)

    return {
        "median_views": median_views,
        "median_skip": round(median_skip, 1) if median_skip is not None else None,
        "median_watch": round(median_watch, 1) if median_watch is not None else None,
    }


def _daily(session: Session, days: int = 30, account_id: str | None = None) -> list[dict[str, Any]]:
    since = date.today() - timedelta(days=days)
    stmt = select(AccountDailyMetric).where(AccountDailyMetric.date >= since)
    if account_id:
        stmt = stmt.where(AccountDailyMetric.account_id == account_id)
    rows = (
        session.execute(
            stmt.order_by(AccountDailyMetric.date)
        )
        .scalars()
        .all()
    )
    return [
        {
            "date": r.date.isoformat(),
            "views": r.views,
            "reach": r.reach,
            "profile_views": r.profile_views,
            "followers": r.follower_count,
        }
        for r in rows
    ]


def _reel_window(
    rows: list[dict[str, Any]], start: date, end: date
) -> tuple[int | None, int | None]:
    """Views/reach ka jod un reels ka jo is window me post hue.

    Fallback tab use hota hai jab Meta account-level views/reach na de -
    kuch accounts par woh metric milta hi nahi.
    """
    views, reach = [], []
    for r in rows:
        posted = r.get("posted_at")
        if not posted:
            continue
        try:
            day = date.fromisoformat(str(posted)[:10])
        except ValueError:
            continue
        if not (start <= day <= end):
            continue
        if r.get("views") is not None:
            views.append(r["views"])
        if r.get("reach") is not None:
            reach.append(r["reach"])
    return (sum(views) if views else None, sum(reach) if reach else None)


def _sum_window(daily: list[dict[str, Any]], start: date, end: date, key: str) -> int | None:
    vals = [d[key] for d in daily if d[key] is not None and start <= date.fromisoformat(d["date"]) <= end]
    return sum(vals) if vals else None


def _observations(
    rows: list[dict[str, Any]],
    stats: dict[str, Any],
    trend: dict[str, Any],
    followers: int | None,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    with_data = [r for r in rows if r["has_data"]]
    if not with_data:
        return [
            {
                "tone": "info",
                "title": "Data abhi nahi aaya",
                "text": "Pehla sync chalayein. Reels ki insights aane me 48 ghante tak lag sakte hain.",
            }
        ]

    best = max(with_data, key=lambda r: r["views"] or 0)
    if best["vs_median"] is not None and best["vs_median"] > 30:
        out.append(
            {
                "tone": "good",
                "title": "Sabse strong reel",
                "text": f"'{_short(best['caption'], 45) or 'Reel'}' ne aapke median se {best['vs_median']:.0f}% zyada views laaye "
                f"({best['views']:,} views). Iska hook/format next reel me dohrayein.",
            }
        )

    if stats["median_skip"] is not None and stats["median_skip"] > 55:
        out.append(
            {
                "tone": "warn",
                "title": "Hook kamzor hai",
                "text": f"Aapke reels ka median skip rate {stats['median_skip']:.0f}% hai — matlab aadhe se zyada log pehle "
                "3 second me nikal jaate hain. Pehla frame aur pehli line badlein.",
            }
        )

    save_rates = [r["save_rate"] for r in with_data if r["save_rate"] is not None]
    if save_rates and statistics.median(save_rates) < 0.8:
        out.append(
            {
                "tone": "warn",
                "title": "Saves kam hain",
                "text": f"Median save rate {statistics.median(save_rates):.2f}% hai. Saves reach badhate hain — reel ke end me "
                "ek clear 'save kar lo' CTA ya checklist rakhein.",
            }
        )

    if stats["median_watch"] is not None:
        out.append(
            {
                "tone": "info",
                "title": "Average watch time",
                "text": f"Median average watch time {stats['median_watch']:.1f} second hai. Jinke skip rate kam hai unka watch "
                "time zyada hai — matlab pehle 3 second pe mehnat sabse zyada return deti hai.",
            }
        )

    if trend.get("delta_pct") is not None:
        tone = "good" if trend["delta_pct"] >= 0 else "warn"
        arrow = "+" if trend["delta_pct"] >= 0 else ""
        out.append(
            {
                "tone": tone,
                "title": "Pichhle 7 din",
                "text": f"Views {arrow}{trend['delta_pct']:.0f}% pichhle hafte ke muqable "
                f"({trend.get('views_7d') or 0:,} vs {trend.get('views_prev_7d') or 0:,}).",
            }
        )

    weekday_rows = [r for r in with_data if r["posted_weekday"]]
    if len(weekday_rows) >= 6:
        by_day: dict[str, list[int]] = {}
        for r in weekday_rows:
            by_day.setdefault(r["posted_weekday"], []).append(r["views"] or 0)
        avg_by_day = {d: statistics.mean(v) for d, v in by_day.items() if v}
        if avg_by_day:
            top_day = max(avg_by_day, key=avg_by_day.get)
            out.append(
                {
                    "tone": "info",
                    "title": "Best posting day",
                    "text": f"Aapke data me {top_day} ko post kiye reels ka average sabse zyada hai "
                    f"({int(avg_by_day[top_day]):,} views). Sample chhota hai, isliye isse trend samjhein, rule nahi.",
                }
            )

    if followers and with_data:
        reach_ratios = [r["reach_pct_followers"] for r in with_data if r["reach_pct_followers"]]
        if reach_ratios:
            out.append(
                {
                    "tone": "info",
                    "title": "Follower reach",
                    "text": f"Median reel aapke {statistics.median(reach_ratios):.0f}% followers tak pahunch raha hai. "
                    "Isse zyada matlab non-follower reach kaam kar raha hai.",
                }
            )

    return out



def _reel_summary(row: dict[str, Any]) -> dict[str, Any]:
    """Ek reel ka compact card - comparison view ke liye."""
    return {
        "id": row["id"],
        "caption": row["short_caption"],
        "permalink": row["permalink"],
        "thumbnail": row["thumbnail"],
        "posted_label": row["posted_label"],
        "verdict": row["verdict"],
        "views": row["views"],
        "reach": row["reach"],
        "likes": row["likes"],
        "comments": row["comments"],
        "shares": row["shares"],
        "saves": row["saves"],
        "eng_rate": row["eng_rate"],
        "watch_s": row["watch_s"],
        "skip_rate": row["skip_rate"],
        "vs_median": row["vs_median"],
        "percentile": row["percentile"],
    }


def _avg(rows: list[dict[str, Any]], key: str) -> float | None:
    vals = [r[key] for r in rows if r.get(key) is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def build_compare(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Ek hi din ke 3 sabse strong vs 3 sabse kamzor reels.

    Alag-alag din ki reels compare karna galat hai (purani reel ko zyada
    waqt mila hota hai), isliye pehle sabse naya din chunte hain jisme
    kam se kam 4 reels hon. Aisa din na mile to sabhi reels par fallback.
    """
    with_data = [r for r in rows if r.get("views") is not None]

    by_day: dict[str, list[dict[str, Any]]] = {}
    for row in with_data:
        posted = row.get("posted_at")
        if not posted:
            continue
        by_day.setdefault(str(posted)[:10], []).append(row)

    scope_date = None
    for day in sorted(by_day, reverse=True):
        if len(by_day[day]) >= 4:
            scope_date = day
            break
    if scope_date:
        with_data = by_day[scope_date]

    ordered = sorted(with_data, key=lambda r: r["views"] or 0, reverse=True)
    top = ordered[:3]
    bottom = ordered[-3:][::-1] if len(ordered) > 3 else []
    if len(ordered) <= 3:
        bottom = []

    keys = ("views", "reach", "likes", "comments", "shares", "saves",
            "eng_rate", "watch_s", "skip_rate")
    return {
        "top": [_reel_summary(r) for r in top],
        "bottom": [_reel_summary(r) for r in bottom],
        "avg": {
            "top": {k: _avg(top, k) for k in keys},
            "bottom": {k: _avg(bottom, k) for k in keys},
        },
        "enough_data": len(ordered) >= 4,
        "total_compared": len(ordered),
        "scope_date": scope_date,
        "days_available": len(by_day),
    }

def build_dashboard(session: Session, limit: int = 60, account_id: str | None = None) -> dict[str, Any]:
    if account_id:
        account = session.get(Account, account_id)
    else:
        account = session.execute(select(Account)).scalars().first()
    followers = account.followers_count if account else None

    rows = load_reels(session, limit=limit, account_id=account_id)
    stats = _decorate(rows, followers)
    daily = _daily(session, days=30, account_id=account_id)

    today = date.today()
    w1_start, w1_end = today - timedelta(days=6), today
    w0_start, w0_end = today - timedelta(days=13), today - timedelta(days=7)

    views_7d = _sum_window(daily, w1_start, w1_end, "views")
    views_prev = _sum_window(daily, w0_start, w0_end, "views")
    reach_7d = _sum_window(daily, w1_start, w1_end, "reach")
    reach_prev = _sum_window(daily, w0_start, w0_end, "reach")

    # Account-level metric na ho to reels ke apne numbers se jod lete hain,
    # warna dashboard par sirf dash dikhta rehta hai.
    views_source = "account" if views_7d is not None else None
    reach_source = "account" if reach_7d is not None else None
    if views_7d is None:
        views_7d, _ = _reel_window(rows, w1_start, w1_end)
        views_prev, _ = _reel_window(rows, w0_start, w0_end)
        views_source = "reels" if views_7d is not None else None
    if reach_7d is None:
        _, reach_7d = _reel_window(rows, w1_start, w1_end)
        _, reach_prev = _reel_window(rows, w0_start, w0_end)
        reach_source = "reels" if reach_7d is not None else None

    delta = None
    if views_7d is not None and views_prev:
        delta = round((views_7d / views_prev - 1) * 100, 1)

    trend = {
        "views_7d": views_7d,
        "views_prev_7d": views_prev,
        "reach_7d": reach_7d,
        "reach_prev_7d": reach_prev,
        "delta_pct": delta,
    }

    # ---- follower growth (account-level daily rows se) ----
    series: list[dict[str, Any]] = []
    prev_followers: int | None = None
    for row in daily:
        value = row.get("followers")
        if value is None:
            continue
        delta = None if prev_followers is None else value - prev_followers
        series.append({"date": row["date"], "followers": value, "delta": delta})
        prev_followers = value

    last7 = [s for s in series if date.fromisoformat(s["date"]) >= w1_start]
    gain_7d = None
    if len(last7) >= 2:
        gain_7d = last7[-1]["followers"] - last7[0]["followers"]
    deltas = [s["delta"] for s in series if s["delta"] is not None]
    best_day = max(series, key=lambda s: s["delta"] or 0, default=None) if deltas else None
    worst_day = min(series, key=lambda s: s["delta"] or 0, default=None) if deltas else None

    followers_block = {
        "series": series[-60:],
        "gain_7d": gain_7d,
        "best_day": best_day,
        "worst_day": worst_day,
        "avg_daily": round(statistics.mean(deltas), 1) if deltas else None,
        "days": len(series),
    }

    # ---- profile views (account-level, roz) ----
    profile_series = [
        {"date": row["date"], "value": row["profile_views"]}
        for row in daily if row.get("profile_views") is not None
    ]
    profile_7d = [
        s for s in profile_series if date.fromisoformat(s["date"]) >= w1_start
    ]
    profile_block = {
        "series": profile_series[-60:],
        "sum_7d": sum(s["value"] for s in profile_7d) if profile_7d else None,
        "best": max(profile_7d, key=lambda s: s["value"], default=None) if profile_7d else None,
        "days": len(profile_series),
    }

    eng_rates = [r["eng_rate"] for r in rows if r["eng_rate"] is not None]
    last_sync = session.execute(select(SyncLog).order_by(SyncLog.id.desc()).limit(1)).scalars().first()

    # charts: last 20 reels, oldest -> newest
    chart_rows = [r for r in rows if r["has_data"]][:20][::-1]
    bars = {
        "labels": [r["posted_label"] for r in chart_rows],
        "views": [r["views"] for r in chart_rows],
        "reach": [r["reach"] for r in chart_rows],
        "median": stats["median_views"],
    }
    scatter = [
        {"x": r["skip_rate"], "y": r["watch_s"], "label": r["posted_label"], "views": r["views"]}
        for r in rows
        if r["skip_rate"] is not None and r["watch_s"] is not None
    ]

    return {
        "account": {
            "id": account.id if account else None,
            "username": account.username if account else None,
            "followers": followers,
            "media_count": account.media_count if account else None,
        },
        "kpi": {
            "followers": followers,
            "views_7d": views_7d,
            "reach_7d": reach_7d,
            "views_7d_source": views_source,
            "reach_7d_source": reach_source,
            "avg_eng_rate": round(statistics.mean(eng_rates), 2) if eng_rates else None,
            "median_views": stats["median_views"],
            "reels_tracked": len(rows),
        },
        "stats": stats,
        "trend": trend,
        "reels": rows,
        "charts": {"bars": bars, "scatter": scatter, "daily": daily},
        "followers": followers_block,
        "compare": build_compare(rows),
        "profile": profile_block,
        "observations": _observations(rows, stats, trend, followers),
        "last_sync": (
            {
                "at": last_sync.finished_at.isoformat() if last_sync and last_sync.finished_at else None,
                "status": last_sync.status if last_sync else None,
                "message": last_sync.message if last_sync else None,
                "reels": last_sync.reels_synced if last_sync else None,
            }
            if last_sync
            else None
        ),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
    }
