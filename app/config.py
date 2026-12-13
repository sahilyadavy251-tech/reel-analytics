"""Settings loaded from environment (.env supported)."""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _s(name: str, default: str = "") -> str:
    return (os.getenv(name) or default).strip()


def _i(name: str, default: int) -> int:
    try:
        return int(_s(name) or default)
    except ValueError:
        return default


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
    oauth_scopes: str = _s("OAUTH_SCOPES")
    public_base_url: str = _s("PUBLIC_BASE_URL")
    max_media: int = _i("MAX_MEDIA", 200)

    # --- App ---
    database_url: str = _s("DATABASE_URL", "sqlite:///./data/analytics.db")
    dashboard_password: str = _s("DASHBOARD_PASSWORD")
    sync_secret: str = _s("SYNC_SECRET", "change-me-please")
    enable_scheduler: bool = _s("ENABLE_SCHEDULER", "1") == "1"
    sync_hour: int = _i("SYNC_HOUR", 6)
    sync_tz: str = _s("SYNC_TZ", "Asia/Kolkata")
    mock: bool = _s("MOCK", "0") == "1"

    @property
    def token_refresh_days(self) -> int:
        """Refresh the token when it has fewer than this many days left."""
        return 7


settings = Settings()
