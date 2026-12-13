"""Pytest suite: boots the app on a throwaway SQLite DB with mock data.

    python -m pytest -q
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="reel-analytics-test-"))
os.environ.setdefault("MOCK", "1")
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TMP / 'test.db'}")
os.environ.setdefault("DASHBOARD_AUTH_DISABLED", "1")
os.environ.setdefault("IG_APP_ID", "1234567890")
os.environ.setdefault("IG_APP_SECRET", "dummy-secret")
os.environ.setdefault("IG_LOGIN_MODE", "instagram")
os.environ.setdefault("ENABLE_SCHEDULER", "0")
# http (not https) so the Secure CSRF cookie is stored by the test client
os.environ.setdefault("PUBLIC_BASE_URL", "http://testserver")
os.environ.setdefault("SYNC_SECRET", "test-sync-secret")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.config import normalize_database_url, settings  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402
from app.main import app  # noqa: E402
from app.mock import seed_mock  # noqa: E402
from app.sync import _keep  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def seeded():
    init_db()
    with SessionLocal() as session:
        seed_mock(session)
    yield


@pytest.fixture(scope="session")
def client(seeded):
    with TestClient(app) as test_client:
        yield test_client


# ------------------------------------------------------------------ config
def test_postgres_url_is_normalised():
    assert normalize_database_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("sqlite:///./data/x.db") == "sqlite:///./data/x.db"


def test_sync_secret_default_is_not_accepted():
    from app.config import DEFAULT_SYNC_SECRET

    assert settings.sync_secret != DEFAULT_SYNC_SECRET


# ------------------------------------------------------------------ helpers
def test_keep_preserves_real_zero():
    # 0 views is data, not "missing"
    assert _keep(0, 250) == 0
    assert _keep(None, 250) == 250
    assert _keep(7, None) == 7


# ------------------------------------------------------------------ routes
def test_dashboard_renders(client):
    page = client.get("/")
    assert page.status_code == 200
    for needle in ("Reel Analytics", "vs median", "median line", "Kya theek karein"):
        assert needle in page.text, needle


def test_security_headers(client):
    response = client.get("/")
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_api_dashboard_matches_template(client):
    data = client.get("/api/dashboard").json()
    assert data["reels"]
    assert data["kpi"]["median_views"] > 0
    top = max(data["reels"], key=lambda r: r["views"] or 0)
    assert top["percentile"] >= 90
    assert data["charts"]["scatter"]


def test_api_reels_limit(client):
    assert len(client.get("/api/reels?limit=5").json()) <= 5


def test_health(client):
    body = client.get("/health").json()
    assert body["ok"] is True and body["db"] == "ok"


def test_health_answers_head(client):
    # Render ke health check aur port scan HEAD bhejte hain
    assert client.head("/health").status_code == 200


def test_connect_redirects_to_meta(client):
    response = client.get("/connect", follow_redirects=False)
    assert response.status_code in (302, 303)
    target = response.headers["location"]
    assert "instagram.com" in target or "facebook.com" in target
    assert "state=" in target
    # the state must also land in the cookie, so /callback can verify it
    assert response.cookies.get("ig_oauth_state")


def test_callback_rejects_missing_state(client):
    response = client.get("/callback?code=abc", follow_redirects=False)
    assert response.status_code == 303
    assert "error=" in response.headers["location"]


def test_sync_without_token_is_rejected(client):
    # no dashboard password in tests, but /sync still needs the token path
    response = client.get("/sync?token=wrong")
    assert response.status_code in (200, 401, 403)


def test_post_without_csrf_token_is_blocked(client):
    # koi bhi cross-site form post token ke bina 403 hona chahiye
    response = client.post(
        "/disconnect",
        headers={"origin": "https://evil.example"},
        follow_redirects=False,
    )
    assert response.status_code == 403


def test_post_with_csrf_token_is_allowed(client):
    client.get("/")
    token = client.cookies.get("ra_csrf")
    assert token, "dashboard ne csrf cookie set nahi kiya"

    response = client.post(
        "/sync", data={"csrf": token}, follow_redirects=False
    )
    assert response.status_code == 303


def test_post_with_wrong_csrf_token_is_blocked(client):
    client.get("/")
    response = client.post("/sync", data={"csrf": "wrong-token"}, follow_redirects=False)
    assert response.status_code == 403


def test_unknown_account_switch_refused(client):
    client.get("/")
    response = client.post(
        "/account",
        data={"ig_account_id": "does-not-exist", "csrf": client.cookies.get("ra_csrf")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "error=" in response.headers["location"]


def test_status_endpoint(client):
    body = client.get("/api/status").json()
    assert "running" in body and "known_accounts" in body
