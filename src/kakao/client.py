"""Async HTTP client for KakaoPage BFF REST API with rate limiting and retry handling."""

from __future__ import annotations

from typing import Any, Optional

import httpx

from src.core.config import KakaoConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.core.rate_limiter import AsyncRateLimiter
from src.utils.retry import (
    ApiSchemaChangedError,
    PermanentRequestError,
    RecoverableRequestError,
    classify_http_status,
    retry_async,
)

logger = get_logger("kakao.client")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://page.kakao.com/",
    "Origin": "https://page.kakao.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}


class KakaoPageClient:
    """Managed async client communicating with KakaoPage's live BFF endpoints."""

    def __init__(
        self,
        config: KakaoConfig,
        *,
        progress: Optional[ProgressDisplay] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.config = config
        self.progress = progress
        self.rate_limiter = AsyncRateLimiter(
            requests_per_second=config.requests_per_second,
            burst_size=config.burst_size,
        )
        self._transport = transport
        self._client: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "KakaoPageClient":
        limits = httpx.Limits(
            max_connections=max(20, self.config.pagination_concurrency * 3),
            max_keepalive_connections=max(10, self.config.pagination_concurrency * 2),
        )
        self._client = httpx.AsyncClient(
            base_url=self.config.base_url.rstrip("/"),
            headers=DEFAULT_HEADERS,
            timeout=httpx.Timeout(self.config.timeout_seconds),
            limits=limits,
            http2=self._transport is None,
            follow_redirects=True,
            transport=self._transport,
        )
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _require_client(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("KakaoPageClient must be used inside an 'async with' block.")
        return self._client

    async def _get_json(self, path: str, params: Optional[dict[str, Any]] = None, context: str = "kakao") -> dict[str, Any]:
        client = self._require_client()

        async def _attempt() -> dict[str, Any]:
            await self.rate_limiter.acquire()
            resp = await client.get(path, params=params)
            if resp.status_code == 429:
                retry_after = float(resp.headers.get("Retry-After", "5") or 5)
                await self.rate_limiter.pause_for(min(retry_after, 30.0))

            err = classify_http_status(resp.status_code, str(resp.url), resp.headers.get("Retry-After"))
            if err is not None:
                if self.progress:
                    self.progress.metrics.failed_requests += 1
                raise err

            try:
                data = resp.json()
            except Exception as exc:
                if self.progress:
                    self.progress.metrics.failed_requests += 1
                raise RecoverableRequestError(f"Invalid JSON from KakaoPage ({resp.url}): {exc}") from exc

            if not isinstance(data, dict):
                raise ApiSchemaChangedError(f"Unexpected non-object JSON payload from KakaoPage ({resp.url})")

            result_code = data.get("result_code")
            if result_code is not None and result_code != 0:
                msg = data.get("message") or data.get("message_key") or "unknown error"
                if result_code in (-100, -500, 500, 503, 429):
                    if self.progress:
                        self.progress.metrics.failed_requests += 1
                    raise RecoverableRequestError(f"KakaoPage API error code {result_code}: {msg}")
                raise PermanentRequestError(f"KakaoPage API rejected request (code={result_code}): {msg}")

            if self.progress:
                self.progress.metrics.requests_completed += 1
            return data

        return await retry_async(
            _attempt,
            max_retries=self.config.max_retries,
            backoff_base=self.config.retry_backoff_base,
            backoff_max=self.config.retry_backoff_max,
            context=context,
        )

    async def get_subtab_list(self) -> dict[str, Any]:
        """Fetch root navigation menus and screens dynamically."""
        data = await self._get_json("/api/gateway/view/v2/subtab/list", context="kakao.subtab_list")
        result = data.get("result")
        if not isinstance(result, dict) or not isinstance(result.get("menu"), list):
            raise ApiSchemaChangedError("KakaoPage subtab/list response missing 'result.menu' list")
        return result

    async def get_genre_page(
        self,
        *,
        category_uid: int,
        subcategory_uid: int,
        screen_uid: int,
        page: int = 0,
        sort_type: str = "UPDATE",
        is_complete: bool = False,
    ) -> dict[str, Any]:
        """Fetch one 0-indexed page of titles from KakaoPage's landing/genre BFF endpoint."""
        params: dict[str, Any] = {
            "category_uid": category_uid,
            "subcategory_uid": subcategory_uid,
            "sort_type": sort_type,
            "is_complete": "true" if is_complete else "false",
            "screen_uid": screen_uid,
            "page": page,
        }
        data = await self._get_json(
            "/api/gateway/view/v1/landing/genre",
            params=params,
            context=f"kakao.genre[{category_uid}:{subcategory_uid} p={page}]",
        )
        result = data.get("result")
        if not isinstance(result, dict) or "list" not in result:
            raise ApiSchemaChangedError(
                f"KakaoPage landing/genre response missing 'result.list' (cat={category_uid}, sub={subcategory_uid}, p={page})"
            )
        return result

    async def get_content_overview(self, series_id: str | int) -> dict[str, Any]:
        """Fetch title detail overview (exact view_count, episode count, authors, related series)."""
        data = await self._get_json(
            "/api/gateway/api/v1/content/overview",
            params={"series_id": str(series_id)},
            context=f"kakao.overview[{series_id}]",
        )
        result = data.get("result")
        if not isinstance(result, dict):
            raise ApiSchemaChangedError(f"KakaoPage content/overview missing 'result' for series_id={series_id}")
        return result
