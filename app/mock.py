"""Demo data so the dashboard can be seen before Meta gives API access.

    MOCK=1 python -m app.mock

Fake reels, fake numbers - only for checking the UI and the maths.
"""
from __future__ import annotations

import random
from datetime import date, datetime, timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from .models import (Account, AccountDailyMetric, AppState, IGAccount, Media,
                     MediaSnapshot, SyncLog)
from .timeutil import utcnow

CAPTIONS = [
    "3 mistakes jo har naye creator karta hai",
    "Mera editing workflow 60 second me",
    "Phone se cinematic shot kaise lein",
    "Ye transition try karo, views pakke",
    "Content calendar banane ka aasan tarika",
    "Reels pe 1 lakh views kaise aaye - breakdown",
    "Hook likhne ke 5 formula",
    "Mera fav budget setup under 20k",
    "POV: Monday morning shoot day",
    "Aapka engagement rate kitna hona chahiye",
    "Reject hui brand deal se kya seekha",
    "Lighting setup jo 500 rupaye me bana",
    "Carousel vs reel - kya better chalta hai",
    "Instagram algorithm ka sach",
    "7 din me 7 reels - mera result",
    "Editing apps jo main use karta hoon",
    "Kaise pata karein reel chalega ya nahi",
    "Client ko pitch karne ka script",
    "Behind the scenes: ad shoot",
    "Thumbnail kaise choose karein",
    "Analytics padhna seekho in 40 second",
    "Sabse zyada saves wala reel ka format",
    "Mera sabse bada flop aur uski wajah",
    "Q&A: creator banne ke sawaal",
    "Trend kaise pakdein bina late hue",
    "Ek reel, teen platforms - repurpose",
]


def seed_mock(session: Session, reels: int = 26, days: int = 60, reset: bool = True) -> dict:
    if reset:
        for model in (MediaSnapshot, Media, AccountDailyMetric, Account, IGAccount,
                      SyncLog, AppState):
            session.execute(delete(model))
        session.commit()

    rnd = random.Random(11)
    now = utcnow()

    account = Account(
        id="17841400000000000",
        username="demo.creator",
        followers_count=8420,
        media_count=reels + 30,
        updated_at=now,
    )
    session.merge(account)

    base = 5200
    for i in range(reels):
        posted = now - timedelta(days=int(i * (days / reels)) + 1, hours=rnd.randint(0, 12))
        media_id = f"mock_{i:03d}"

        luck = rnd.random()
        if luck > 0.9:
            views = int(base * rnd.uniform(2.4, 4.2))  # viral
        elif luck > 0.7:
            views = int(base * rnd.uniform(1.2, 2.0))
        elif luck < 0.2:
            views = int(base * rnd.uniform(0.25, 0.6))
        else:
            views = int(base * rnd.uniform(0.75, 1.25))

        reach = int(views * rnd.uniform(0.55, 0.85))
        likes = int(reach * rnd.uniform(0.03, 0.11))
        comments = int(likes * rnd.uniform(0.01, 0.08))
        saves = int(reach * rnd.uniform(0.002, 0.02))
        shares = int(reach * rnd.uniform(0.001, 0.015))
        watch_s = rnd.uniform(3.2, 18.5)
        skip = max(12.0, min(88.0, 100 - watch_s * rnd.uniform(3.0, 5.4)))

        session.merge(
            Media(
                id=media_id,
                account_id=account.id,
                product_type="REELS",
                media_type="VIDEO",
                caption=CAPTIONS[i % len(CAPTIONS)],
                permalink=f"https://www.instagram.com/reel/{media_id}/",
                thumbnail_url="",
                posted_at=posted,
                like_count=likes,
                comments_count=comments,
                first_seen_at=now,
                last_seen_at=now,
            )
        )
        session.merge(
            MediaSnapshot(
                media_id=media_id,
                snapshot_date=date.today(),
                views=views,
                reach=reach,
                likes=likes,
                comments=comments,
                shares=shares,
                saves=saves,
                total_interactions=likes + comments + saves + shares,
                avg_watch_time_ms=watch_s * 1000,
                total_watch_time_ms=watch_s * 1000 * views * 0.35,
                skip_rate=round(skip, 2),
                raw_json="{}",
            )
        )

    followers = 7900
    for d in range(days, -1, -1):
        day = date.today() - timedelta(days=d)
        followers += rnd.randint(-6, 22)
        views = int(rnd.uniform(1800, 9200) * (1.25 if d < 7 else 1.0))
        session.merge(
            AccountDailyMetric(
                account_id=account.id,
                date=day,
                views=views,
                reach=int(views * rnd.uniform(0.5, 0.8)),
                profile_views=int(views * rnd.uniform(0.02, 0.06)),
                follower_count=followers,
                updated_at=now,
            )
        )

    session.merge(IGAccount(id=account.id, username=account.username,
                            followers_count=account.followers_count, last_seen_at=now))
    session.merge(AppState(key="active_ig_user_id", value=account.id))
    session.merge(
        SyncLog(
            started_at=now - timedelta(seconds=40),
            finished_at=now,
            status="ok",
            message="mock data",
            reels_synced=reels,
        )
    )
    session.commit()
    return {"ok": True, "reels": reels, "days": days, "mock": True}


if __name__ == "__main__":  # MOCK=1 python -m app.mock
    from .db import SessionLocal, init_db

    init_db()
    with SessionLocal() as s:
        print(seed_mock(s))
