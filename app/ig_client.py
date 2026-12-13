"""Thin, dependency-free client for the official Instagram Graph API.

Works with both official login flavours:

  * Unified Login        host = graph.facebook.com   (Meta's choice for new apps)
  * Instagram Login      host = graph.instagram.com  (older setup)

Nothing here scrapes instagram.com: every number comes from an endpoint that
Meta documents, and every call is made with your own access token.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from .logging_setup import get_logger

log = get_logger(__name__)

# Metrics that exist on a REELS media object. Missing ones are simply skipped:
# the API returns an empty data set (not 0) when a metric is unavailable.
REEL_METRICS: tuple[str, ...] = (
    "views",
    "reach",
    "likes",
    "comments",
    "shares",
    "saved",
    "total_interactions",
    "ig_reels_avg_watch_time",
    "ig_reels_video_view_total_time",
    "reels_skip_rate",
)

ACCOUNT_METRICS: tuple[str, ...] = ("reach", "views", "profile_views", "follower_count")

MEDIA_FIELDS = (
    "id,caption,media_type,media_product_type,permalink,"
    "thumbnail_url,timestamp,like_count,comments_count"
)


class IGError(Exception):
    """Any failure coming from the Instagram API."""

    def __init__(self, message: str, code: Any = None, subcode: Any = None, status: Any = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.subcode = subcode
        self.status = status

    def __str__(self) -> str:  # pragma: no cover - display only
        bits = [self.message]
        if self.code is not None:
            bits.append(f"code={self.code}")
        if self.subcode is not None:
            bits.append(f"subcode={self.subcode}")
        return " ".join(bits)


class IGClient:
    def __init__(
        self,
        access_token: str,
        ig_user_id: str | None = None,
        host: str = "graph.facebook.com",
        version: str = "v23.0",
        app_id: str | None = None,
        app_secret: str | None = None,
        timeout: float = 30.0,
        max_retries: int = 2,
    ) -> None:
        if not access_token:
            raise IGError("Access token missing: set IG_ACCESS_TOKEN in .env")
        self.access_token = access_token
        self.ig_user_id = ig_user_id
        self.host = host
        self.version = version
        self.app_id = app_id
        self.app_secret = app_secret
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))

    # ------------------------------------------------------------------ http
    # Meta throws transient 500s and rate-limit 429s (code 4 / 17 / 32) that
    # succeed on the next try. Retrying here keeps a whole daily sync from
    # failing because of one hiccup.
    RETRYABLE_STATUS = {429, 500, 502, 503, 504}
    RETRYABLE_CODES = {1, 2, 4, 17, 32, 341}

    def _request(self, path_or_url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if path_or_url.startswith("http"):
            url = path_or_url
        else:
            url = f"https://{self.host}/{self.version}/{path_or_url.lstrip('/')}"

        query = dict(params or {})
        query.setdefault("access_token", self.access_token)

        last_error: IGError | None = None
        for attempt in range(self.max_retries + 1):
            if attempt:
                time.sleep(min(2 ** attempt, 8))
            try:
                return self._request_once(url, query)
            except IGError as exc:
                last_error = exc
                if not self._retryable(exc):
                    raise
                log.warning("Instagram API call failed (attempt %s/%s): %s",
                            attempt + 1, self.max_retries + 1, exc)

        raise last_error or IGError("Instagram API call failed")

    def post(self, path_or_url: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
        """POST for comment replies and messages (write endpoints)."""
        url = (path_or_url if path_or_url.startswith("http")
               else f"https://{self.host}/{self.version}/{path_or_url.lstrip('/')}")
        payload = dict(data or {})
        payload.setdefault("access_token", self.access_token)
        try:
            response = httpx.post(url, data=payload, timeout=self.timeout)
        except httpx.HTTPError as exc:
            raise IGError(f"Network error: {exc}") from exc
        try:
            body = response.json()
        except ValueError as exc:
            raise IGError(f"Non-JSON response (HTTP {response.status_code})",
                          status=response.status_code) from exc
        if isinstance(body, dict) and body.get("error"):
            err = body["error"]
            raise IGError(str(err.get("message", "Unknown API error")),
                          code=err.get("code"), subcode=err.get("error_subcode"),
                          status=response.status_code)
        if response.status_code >= 400:
            raise IGError(f"HTTP {response.status_code}", status=response.status_code)
        return body

    def _retryable(self, exc: IGError) -> bool:
        if exc.status in self.RETRYABLE_STATUS:
            return True
        return exc.code in self.RETRYABLE_CODES

    def _request_once(self, url: str, query: dict[str, Any]) -> dict[str, Any]:
        try:
            response = httpx.get(url, params=query, timeout=self.timeout)
        except httpx.HTTPError as exc:
            raise IGError(f"Network error: {exc}") from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise IGError(f"Non-JSON response (HTTP {response.status_code})",
                          status=response.status_code) from exc

        if isinstance(data, dict) and data.get("error"):
            err = data["error"]
            raise IGError(
                str(err.get("message", "Unknown API error")),
                code=err.get("code"),
                subcode=err.get("error_subcode"),
                status=response.status_code,
            )

        if response.status_code >= 400:
            raise IGError(f"HTTP {response.status_code}", status=response.status_code)

        return data

    def resolve_ig_user_id(self) -> str | None:
        """Unified Login ke system-user token me `/me` Instagram account nahi hota.

        Us case me Instagram account id `me/assigned_instagram_accounts` se aati hai;
        purane Facebook-Login apps me Page ke `instagram_business_account` se.
        """
        if self.ig_user_id:
            return self.ig_user_id

        if "facebook.com" in self.host:
            try:
                data = self._request(
                    "me/assigned_instagram_accounts",
                    {"fields": "id,username", "limit": 25},
                )
                rows = data.get("data") or []
                if rows:
                    self.ig_user_id = str(rows[0].get("id"))
                    return self.ig_user_id
            except IGError:
                pass

            try:
                pages = self._request(
                    "me/accounts",
                    {"fields": "instagram_business_account{id,username}", "limit": 25},
                )
                for page in pages.get("data") or []:
                    ig = page.get("instagram_business_account") or {}
                    if ig.get("id"):
                        self.ig_user_id = str(ig["id"])
                        return self.ig_user_id
            except IGError:
                pass

        return None

    def list_accounts(self) -> list[dict[str, Any]]:
        """Token jitne Instagram accounts tak pahunch sakta hai."""
        found: dict[str, dict[str, Any]] = {}

        if "facebook.com" in self.host:
            try:
                data = self._request(
                    "me/assigned_instagram_accounts", {"fields": "id,username", "limit": 50}
                )
                for row in data.get("data") or []:
                    if row.get("id"):
                        found[str(row["id"])] = {
                            "id": str(row["id"]),
                            "username": row.get("username"),
                        }
            except IGError:
                pass

            try:
                pages = self._request(
                    "me/accounts",
                    {"fields": "instagram_business_account{id,username}", "limit": 50},
                )
                for page in pages.get("data") or []:
                    ig = page.get("instagram_business_account") or {}
                    if ig.get("id"):
                        found[str(ig["id"])] = {
                            "id": str(ig["id"]),
                            "username": ig.get("username"),
                        }
            except IGError:
                pass

        if not found and self.ig_user_id:
            found[self.ig_user_id] = {"id": self.ig_user_id, "username": None}

        return list(found.values())

    @property
    def user_path(self) -> str:
        if not self.ig_user_id:
            self.resolve_ig_user_id()
        return self.ig_user_id or "me"

    # ------------------------------------------------------------------ reads
    def me(self) -> dict[str, Any]:
        """Account profile: id, username, followers, media count."""
        attempts = (
            "id,username,followers_count,media_count,profile_picture_url",
            "user_id,username,followers_count,media_count",
            "id,username",
        )
        last: IGError | None = None
        for fields in attempts:
            try:
                return self._request(self.user_path, {"fields": fields})
            except IGError as exc:
                last = exc
                continue
        raise last or IGError("Could not read account profile")

    def list_media(self, page_size: int = 50, max_items: int = 200) -> list[dict[str, Any]]:
        """Newest first, following paging cursors."""
        items: list[dict[str, Any]] = []
        data = self._request(
            f"{self.user_path}/media",
            {"fields": MEDIA_FIELDS, "limit": min(page_size, 100)},
        )
        while True:
            items.extend(data.get("data") or [])
            if len(items) >= max_items:
                break
            nxt = (data.get("paging") or {}).get("next")
            if not nxt:
                break
            data = self._request(nxt)
        return items[:max_items]

    def media_details(self, media_id: str) -> dict[str, Any]:
        """Ek media ke basics - caption/permalink/thumbnail backfill ke liye."""
        return self._request(
            media_id,
            {"fields": "id,caption,permalink,thumbnail_url,timestamp,media_type,media_product_type"},
        )

    @staticmethod
    def _parse_insights(payload: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for item in payload.get("data") or []:
            name = item.get("name")
            if not name:
                continue
            value = None
            total = item.get("total_value")
            if isinstance(total, dict):
                value = total.get("value")
            if value is None:
                values = item.get("values") or []
                if values:
                    value = values[-1].get("value")
            if value is not None:
                out[name] = value
        return out

    def media_insights(self, media_id: str, metrics: tuple[str, ...] = REEL_METRICS) -> dict[str, Any]:
        """Reel insights. Tries one batched call, then falls back per metric.

        Meta rejects a whole batch if any single metric is unavailable for that
        media object, so the per-metric fallback is what actually keeps this
        working across old and new reels.
        """
        try:
            payload = self._request(f"{media_id}/insights", {"metric": ",".join(metrics)})
            parsed = self._parse_insights(payload)
            if parsed:
                return parsed
        except IGError:
            pass

        out: dict[str, Any] = {}
        for metric in metrics:
            try:
                out.update(self._parse_insights(self._request(f"{media_id}/insights", {"metric": metric})))
            except IGError:
                continue
        return out

    def account_insights(self, metrics: tuple[str, ...] = ACCOUNT_METRICS) -> dict[str, Any]:
        """Account level numbers for today."""
        try:
            payload = self._request(
                f"{self.user_path}/insights",
                {"metric": ",".join(metrics), "period": "day", "metric_type": "total_value"},
            )
            parsed = self._parse_insights(payload)
            if parsed:
                return parsed
        except IGError:
            pass

        out: dict[str, Any] = {}
        for metric in metrics:
            try:
                out.update(
                    self._parse_insights(
                        self._request(f"{self.user_path}/insights", {"metric": metric, "period": "day"})
                    )
                )
            except IGError:
                continue
        return out

    # ------------------------------------------------------------------ token
    def refresh_token(self) -> tuple[str, int | None]:
        """Returns (new_token, expires_in_seconds).

        Instagram Login tokens are refreshed with ig_refresh_token; Facebook
        user tokens with fb_exchange_token. Both are documented GET endpoints.
        """
        if "instagram.com" in self.host:
            url = f"https://{self.host}/refresh_access_token"
            params = {"grant_type": "ig_refresh_token", "access_token": self.access_token}
        else:
            if not (self.app_id and self.app_secret):
                raise IGError("IG_APP_ID / IG_APP_SECRET needed to refresh a Facebook token")
            url = f"https://{self.host}/oauth/access_token"
            params = {
                "grant_type": "fb_exchange_token",
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "fb_exchange_token": self.access_token,
            }

        data = self._request(url, params)
        token = data.get("access_token")
        if not token:
            raise IGError("Refresh response did not contain access_token")
        return token, data.get("expires_in")
