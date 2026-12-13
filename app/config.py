"""Settings loaded from environment (.env supported).

Everything the app needs is read here, once, and validated at startup so a
misconfigured deploy fails loudly instead of silently running in an unsafe
state.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()

DEFAULT_SYNC_SECRET = "change-me-please"


def _s(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _i(name: str, default: int) -> int:
    try:
        return int(_s(name) or default)
    except ValueError:
        return default


def _b(name: str, default: bool = False) -> bool:
    value = _s(name)
    if not value:
        return default
    return value.lower() in {"1", "true", "yes", "on"}


def normalize_database_url(url: str) -> str:
    """Render/Heroku style URLs -> a scheme SQLAlchemy 2.x accepts.

    ``postgres://`` and ``postgresql://`` both mean psycopg 3 here, because
    ``psycopg[binary]`` is the only Postgres driver in requirements.txt.
    """
    url = (url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


@dataclass
class Settings:
    # --- Instagram API ---
    ig_user_id: str = _s("IG_USER_ID")
    ig_access_token: str = _s("IG_ACCESS_TOKEN")
    ig_app_id: str = _s("IG_APP_ID")
    ig_app_secret: str = _s("IG_APP_SECRET")
    # graph.facebook.com  = Unified Login (Meta's choice for new apps)
    # graph.instagram.com = older "Instagram API with Instagram Login"
    ig_host: str = _s("IG_HOST", "graph.facebook.com")
    ig_api_version: str = _s("IG_API_VERSION", "v23.0")
    # "instagram" = Business Login for Instagram, "facebook" = Unified Login
    ig_login_mode: str = _s("IG_LOGIN_MODE", "instagram")
    fb_config_id: str = _s("FB_CONFIG_ID")
    # Comments + DM automation
    ig_webhook_verify_token: str = _s("IG_WEBHOOK_VERIFY_TOKEN")
    engage_enabled: bool = _b("ENGAGE_ENABLED", True)
    automation_enabled: bool = _b("AUTOMATION_ENABLED", True)
    automation_cooldown_hours: int = _i("AUTOMATION_COOLDOWN_HOURS", 24)
    # Meta Platform Terms: data sirf zaroorat tak rakho (guidance ~120 din)
    comment_retention_days: int = _i("COMMENT_RETENTION_DAYS", 60)
    oauth_scopes: str = _s("OAUTH_SCOPES")
    public_base_url: str = _s("PUBLIC_BASE_URL")
    max_media: int = _i("MAX_MEDIA", 60)
    ig_timeout: float = float(_i("IG_TIMEOUT_SECONDS", 30))
    ig_max_retries: int = _i("IG_MAX_RETRIES", 2)

    # --- App ---
    database_url: str = normalize_database_url(
        _s("DATABASE_URL", "sqlite:///./data/analytics.db")
    )
    dashboard_password: str = _s("DASHBOARD_PASSWORD")
    sync_secret: str = _s("SYNC_SECRET", DEFAULT_SYNC_SECRET)
    enable_scheduler: bool = _b("ENABLE_SCHEDULER", True)
    sync_hour: int = _i("SYNC_HOUR", 6)
    sync_tz: str = _s("SYNC_TZ", "Asia/Kolkata")
    mock: bool = _b("MOCK", False)

    # --- Ops ---
    app_env: str = _s("APP_ENV", "production")
    log_level: str = _s("LOG_LEVEL", "INFO").upper()
    # Local development only: serve the dashboard with no password at all.
    auth_disabled: bool = _b("DASHBOARD_AUTH_DISABLED", False)

    @property
    def token_refresh_days(self) -> int:
        """Refresh the token when it has fewer than this many days left."""
        return 7

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"production", "prod"}

    @property
    def uses_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def cookie_secure(self) -> bool:
        """Secure cookies whenever the app is actually served over HTTPS."""
        base = self.public_base_url or ""
        if base:
            return base.startswith("https://")
        return self.is_production

    @property
    def uses_localhost(self) -> bool:
        base = self.public_base_url or ""
        return "localhost" in base or "127.0.0.1" in base

    def warnings(self) -> list[str]:
        """Non-fatal problems worth a line in the deploy log."""
        found: list[str] = []
        if not self.dashboard_password and not self.auth_disabled:
            found.append(
                "DASHBOARD_PASSWORD is empty - the dashboard is locked until it is set "
                "(set DASHBOARD_AUTH_DISABLED=1 for local development only)."
            )
        if self.sync_secret == DEFAULT_SYNC_SECRET or not self.sync_secret:
            found.append(
                "SYNC_SECRET is missing or still the default - /sync will reject every call "
                "until a random secret is set."
            )
        if self.uses_sqlite and self.is_production:
            found.append(
                "DATABASE_URL points at SQLite - on Render's free plan the disk is wiped on "
                "every redeploy. Point DATABASE_URL at Postgres (Neon) for permanent data."
            )
        if not self.public_base_url:
            found.append(
                "PUBLIC_BASE_URL is empty - the OAuth redirect URI falls back to the request "
                "host, which breaks behind a proxy. Set it to the public https URL."
            )
        if self.engage_enabled and not self.ig_webhook_verify_token:
            found.append(
                "IG_WEBHOOK_VERIFY_TOKEN is empty - Instagram webhook verification will fail, "
                "so comments/DMs will not arrive."
            )
        if not (self.ig_app_id and self.ig_app_secret):
            found.append("IG_APP_ID / IG_APP_SECRET are empty - the Connect button cannot work.")
        return found


settings = Settings()
