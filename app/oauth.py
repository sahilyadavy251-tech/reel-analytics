"""Official "Connect with Instagram" OAuth flow.

Two supported login types, chosen with IG_LOGIN_MODE:

  instagram (default) -> www.instagram.com/oauth/authorize  (no Facebook Page needed)
  facebook            -> www.facebook.com/dialog/oauth      (Unified Login / config_id)

Either way the user sees Instagram's own permission screen and only the scopes
we ask for are granted. No password ever touches this app.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from urllib.parse import urlencode

import httpx

from .config import settings
from .ig_client import IGError
from .logging_setup import get_logger
from .timeutil import utcnow

log = get_logger(__name__)

TIMEOUT = 30.0

IG_AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
IG_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
IG_LONG_LIVED_URL = "https://graph.instagram.com/access_token"
FB_AUTHORIZE_URL = "https://www.facebook.com/{version}/dialog/oauth"
FB_TOKEN_URL = "https://graph.facebook.com/{version}/oauth/access_token"
FB_GRAPH = "https://graph.facebook.com/{version}"

IG_SCOPES = ("instagram_business_basic", "instagram_business_manage_insights")
FB_SCOPES = (
    "instagram_basic",
    "instagram_manage_insights",
    "pages_show_list",
    "business_management",
)


def login_mode() -> str:
    return (settings.ig_login_mode or "instagram").strip().lower()


def scopes() -> tuple[str, ...]:
    if settings.oauth_scopes:
        return tuple(s.strip() for s in settings.oauth_scopes.split(",") if s.strip())
    return FB_SCOPES if login_mode() == "facebook" else IG_SCOPES


def is_configured() -> bool:
    return bool(settings.ig_app_id and settings.ig_app_secret)


def authorize_url(redirect_uri: str, state: str) -> str:
    """The URL behind the Connect button."""
    if not is_configured():
        raise IGError("IG_APP_ID / IG_APP_SECRET .env me set karein")

    params = {
        "client_id": settings.ig_app_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "state": state,
    }

    if login_mode() == "facebook":
        if settings.fb_config_id:
            # Business Login for Business configuration: scopes live in the config
            params["config_id"] = settings.fb_config_id
        else:
            params["scope"] = ",".join(scopes())
        return FB_AUTHORIZE_URL.format(version=settings.ig_api_version) + "?" + urlencode(params)

    params["scope"] = ",".join(scopes())
    return IG_AUTHORIZE_URL + "?" + urlencode(params)


def _json_or_error(response: httpx.Response, what: str) -> dict:
    """Parse a JSON body, turning an HTTP or OAuth error into a readable IGError."""
    try:
        payload = response.json()
    except ValueError as exc:
        raise IGError(f"{what}: non-JSON response (HTTP {response.status_code})") from exc
    if response.status_code >= 400 or (isinstance(payload, dict) and payload.get("error")):
        detail = payload.get("error_description") or payload.get("error_message") or payload.get("error")
        if isinstance(detail, dict):
            detail = detail.get("message")
        raise IGError(f"{what} failed: {detail or f'HTTP {response.status_code}'}")
    return payload if isinstance(payload, dict) else {}


def _ig_exchange(code: str, redirect_uri: str) -> dict:
    """code -> short-lived token -> 60 day long-lived token."""
    try:
        response = httpx.post(
            IG_TOKEN_URL,
            data={
                "client_id": settings.ig_app_id,
                "client_secret": settings.ig_app_secret,
                "grant_type": "authorization_code",
                "redirect_uri": redirect_uri,
                "code": code,
            },
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise IGError(f"Token exchange failed: network error ({exc})") from exc

    payload = _json_or_error(response, "Token exchange")
    if "access_token" not in payload:
        raise IGError(f"Token exchange failed: {payload.get('error_message') or payload}")

    short_token = payload["access_token"]
    ig_user_id = str(payload.get("user_id") or "")

    long_token, expires_in = short_token, None
    try:
        ll = httpx.get(
            IG_LONG_LIVED_URL,
            params={
                "grant_type": "ig_exchange_token",
                "client_secret": settings.ig_app_secret,
                "access_token": short_token,
            },
            timeout=TIMEOUT,
        ).json()
        long_token = ll.get("access_token") or short_token
        expires_in = ll.get("expires_in")
    except Exception:  # noqa: BLE001 - short-lived token still works for an hour
        pass

    username = None
    try:
        me = httpx.get(
            f"https://graph.instagram.com/{settings.ig_api_version}/me",
            params={"fields": "user_id,username", "access_token": long_token},
            timeout=TIMEOUT,
        ).json()
        username = me.get("username")
        ig_user_id = str(me.get("user_id") or me.get("id") or ig_user_id)
    except Exception:  # noqa: BLE001
        pass

    return {
        "access_token": long_token,
        "expires_in": expires_in,
        "ig_user_id": ig_user_id,
        "username": username,
        "login_mode": "instagram",
    }


def _fb_exchange(code: str, redirect_uri: str) -> dict:
    """Facebook Login: user token -> the Instagram account it can manage."""
    version = settings.ig_api_version
    try:
        response = httpx.get(
            FB_TOKEN_URL.format(version=version),
            params={
                "client_id": settings.ig_app_id,
                "client_secret": settings.ig_app_secret,
                "redirect_uri": redirect_uri,
                "code": code,
            },
            timeout=TIMEOUT,
        )
    except httpx.HTTPError as exc:
        raise IGError(f"Token exchange failed: network error ({exc})") from exc

    payload = _json_or_error(response, "Token exchange")
    token = payload.get("access_token")
    if not token:
        raise IGError(f"Token exchange failed: {payload}")

    ig_user_id, username = "", None

    # Unified Login: the accounts the user shared with the app
    try:
        assigned = httpx.get(
            f"{FB_GRAPH.format(version=version)}/me/assigned_instagram_accounts",
            params={"access_token": token, "fields": "id,username"},
            timeout=TIMEOUT,
        ).json()
        first = (assigned.get("data") or [{}])[0]
        ig_user_id = str(first.get("id") or "")
        username = first.get("username")
    except Exception:  # noqa: BLE001
        pass

    # Older Facebook Login: page -> instagram_business_account
    if not ig_user_id:
        try:
            pages = httpx.get(
                f"{FB_GRAPH.format(version=version)}/me/accounts",
                params={
                    "access_token": token,
                    "fields": "instagram_business_account{id,username}",
                },
                timeout=TIMEOUT,
            ).json()
            for page in pages.get("data") or []:
                ig = (page.get("instagram_business_account") or {})
                if ig.get("id"):
                    ig_user_id = str(ig["id"])
                    username = ig.get("username")
                    break
        except Exception:  # noqa: BLE001
            pass

    return {
        "access_token": token,
        "expires_in": payload.get("expires_in"),
        "ig_user_id": ig_user_id,
        "username": username,
        "login_mode": "facebook",
    }


def exchange_code(code: str, redirect_uri: str) -> dict:
    if login_mode() == "facebook":
        return _fb_exchange(code, redirect_uri)
    return _ig_exchange(code, redirect_uri)


def expiry_from(expires_in: int | None) -> datetime | None:
    if not expires_in:
        return None
    return utcnow() + timedelta(seconds=int(expires_in))
