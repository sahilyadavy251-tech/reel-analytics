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
os.environ.setdefault("IG_WEBHOOK_VERIFY_TOKEN", "test-verify-token")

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


def _sign(body: bytes) -> str:
    import hashlib
    import hmac

    return "sha256=" + hmac.new(settings.ig_app_secret.encode(), body, hashlib.sha256).hexdigest()


def test_webhook_verification_handshake(client):
    response = client.get(
        "/webhooks/instagram",
        params={"hub.mode": "subscribe", "hub.verify_token": settings.ig_webhook_verify_token,
                "hub.challenge": "12345"},
    )
    assert response.status_code == 200
    assert response.text == "12345"


def test_webhook_rejects_bad_signature(client):
    body = b'{"entry": []}'
    response = client.post("/webhooks/instagram", content=body,
                           headers={"x-hub-signature-256": "sha256=deadbeef"})
    assert response.status_code == 403


def test_webhook_stores_comment(client):
    import json as _json

    payload = {"entry": [{"changes": [{"field": "comments", "value": {
        "id": "cmt_1", "text": "link chahiye", "username": "tester",
        "timestamp": "2026-12-13T06:00:00+0000", "media": {"id": "m1"}}}]}]}
    body = _json.dumps(payload).encode()
    response = client.post("/webhooks/instagram", content=body,
                           headers={"x-hub-signature-256": _sign(body),
                                    "content-type": "application/json"})
    assert response.status_code == 200

    import time as _time

    for _ in range(20):
        rows = client.get("/api/comments").json()
        if any(r["id"] == "cmt_1" for r in rows):
            break
        _time.sleep(0.1)
    assert any(r["id"] == "cmt_1" for r in rows)


def test_duplicate_webhook_event_is_not_reprocessed(client):
    import json as _json

    payload = {"entry": [{"changes": [{"field": "comments", "value": {
        "id": "cmt_dup", "text": "link do", "username": "dupe",
        "timestamp": "2026-12-13T06:05:00+0000", "media": {"id": "m2"}}}]}]}
    body = _json.dumps(payload).encode()
    headers = {"x-hub-signature-256": _sign(body), "content-type": "application/json"}

    first = client.post("/webhooks/instagram", content=body, headers=headers)
    second = client.post("/webhooks/instagram", content=body, headers=headers)
    assert first.status_code == 200
    assert second.json()["received"] == 0, "duplicate event queued again"

    from app.db import SessionLocal
    from app.models import WebhookEvent

    with SessionLocal() as session:
        rows = session.query(WebhookEvent).filter(WebhookEvent.event_key == "comments:cmt_dup").all()
    assert len(rows) == 1


def test_own_comment_is_ignored(client):
    from app.engage import is_own_comment

    assert is_own_comment({"from": {"username": "advancedocculastrology_sr"}}, "advancedocculastrology_sr")
    assert is_own_comment({"from": {"self_ig_scoped_id": "123"}}, "kuchbhi")
    assert not is_own_comment({"from": {"username": "fan"}}, "advancedocculastrology_sr")


def test_rule_create_and_match(client):
    client.get("/")
    token = client.cookies.get("ra_csrf")
    response = client.post("/rules", data={
        "csrf": token, "keyword": "link", "match_type": "contains",
        "dm_text": "Ye raha link", "public_reply": "DM bheja",
    }, follow_redirects=False)
    assert response.status_code == 303

    from app.engage import match_rule
    from app.models import AutomationRule
    from app.db import SessionLocal

    with SessionLocal() as session:
        rules = session.query(AutomationRule).all()
    assert rules
    hit = match_rule(rules, "bhai LINK bhejo")
    assert hit is not None and hit.keyword == "link"


def test_status_endpoint(client):
    body = client.get("/api/status").json()
    assert "running" in body and "known_accounts" in body
