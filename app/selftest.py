"""Local smoke test: seeds demo data, renders the dashboard, checks the maths.

    MOCK=1 python -m app.selftest
"""
from __future__ import annotations

import os

os.environ.setdefault("MOCK", "1")
os.environ.setdefault("DATABASE_URL", "sqlite:///./data/selftest.db")
# dummy app credentials so the Connect button can be tested without a real app
os.environ.setdefault("IG_APP_ID", "1234567890")
os.environ.setdefault("IG_APP_SECRET", "dummy-secret")
os.environ.setdefault("IG_LOGIN_MODE", "instagram")
# local smoke test only: no password prompt
os.environ.setdefault("DASHBOARD_AUTH_DISABLED", "1")

from fastapi.testclient import TestClient  # noqa: E402

from .db import SessionLocal, init_db  # noqa: E402
from .main import app  # noqa: E402
from .mock import seed_mock  # noqa: E402


def main() -> None:
    init_db()
    with SessionLocal() as session:
        seed_mock(session)

    client = TestClient(app)

    page = client.get("/")
    assert page.status_code == 200, page.status_code
    html = page.text
    for needle in ("Reel Analytics", "Kya theek karein", "vs median", "median line"):
        assert needle in html, f"missing in page: {needle}"

    data = client.get("/api/dashboard").json()
    reels = data["reels"]
    assert reels, "no reels"
    assert data["kpi"]["median_views"] > 0
    top = max(reels, key=lambda r: r["views"] or 0)
    assert top["percentile"] >= 90, top
    assert data["charts"]["scatter"], "scatter empty"
    assert data["charts"]["bars"]["views"], "bars empty"

    health = client.get("/health").json()
    assert health["ok"] is True

    connect = client.get("/connect", follow_redirects=False)
    assert connect.status_code in (302, 303), connect.status_code
    target = connect.headers.get("location", "")
    assert "instagram.com" in target or "facebook.com" in target, target

    print("PAGE_BYTES", len(html))
    print("REELS", len(reels))
    print("MEDIAN_VIEWS", data["kpi"]["median_views"])
    print("TOP_REEL", top["views"], top["percentile"], top["verdict"])
    print("OBSERVATIONS", len(data["observations"]))
    print("CONNECT_REDIRECT_OK", target.split("?")[0])
    print("SELFTEST OK")


if __name__ == "__main__":
    main()
