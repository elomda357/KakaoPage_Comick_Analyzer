"""Async HTTP client for Comick.dev public REST API with adaptive rate-limit handling."""

from __future__ import annotations

from typing import Any, Optional

import httpx

from src.core.config import ComickConfig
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

logger = get_logger("comick.client")

DEFAULT_COMICK_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Referer": "https://comick.dev/",
    "Origin": "https://comick.dev",
}


class ComickClient:
    """Async REST client for https://api.comick.dev with dynamic quota-aware throttling."""

    def __init__(
        self,
        config: ComickConfig,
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
        self.detail_endpoints_blocked: bool = False
        self._logged_detail_block: bool = False

    async def __aenter__(self) -> "ComickClient":
        limits = httpx.Limits(
            max_connections=max(16, (self.config.search_concurrency + self.config.detail_concurrency) * 2),
            max_keepalive_connections=max(8, self.config.search_concurrency + self.config.detail_concurrency),
        )
        self._client = httpx.AsyncClient(
            base_url=self.config.api_base_url.rstrip("/"),
            headers=DEFAULT_COMICK_HEADERS,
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
            raise RuntimeError("ComickClient must be used inside an 'async with' block.")
        return self._client

    async def _respect_rate_limit_headers(self, resp: httpx.Response) -> None:
        rem_raw = resp.headers.get("x-ratelimit-remaining")
        reset_raw = resp.headers.get("x-ratelimit-reset")
        if rem_raw is not None:
            try:
                remaining = int(rem_raw)
                if remaining <= self.config.min_ratelimit_remaining_pause:
                    reset_secs = float(reset_raw) if reset_raw else 5.0
                    pause = max(1.0, min(reset_secs + 0.5, 35.0))
                    logger.info(
                        f"Comick quota low (remaining={remaining}); pausing domain for {pause:.1f}s"
                    )
                    await self.rate_limiter.pause_for(pause)
            except ValueError:
                pass

    async def _get_json(
        self,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        allow_404: bool = False,
        context: str = "comick",
    ) -> Any:
        client = self._require_client()

        async def _attempt() -> Any:
            await self.rate_limiter.acquire()
            resp = await client.get(path, params=params)
            await self._respect_rate_limit_headers(resp)

            if allow_404 and resp.status_code == 404:
                if self.progress:
                    self.progress.metrics.requests_completed += 1
                return None

            if resp.status_code == 429:
                reset_hdr = resp.headers.get("Retry-After") or resp.headers.get("x-ratelimit-reset") or "10"
                try:
                    pause = min(float(reset_hdr) + 1.0, 45.0)
                except ValueError:
                    pause = 10.0
                await self.rate_limiter.pause_for(pause)

            err = classify_http_status(
                resp.status_code,
                str(resp.url),
                resp.headers.get("Retry-After") or resp.headers.get("x-ratelimit-reset"),
            )
            if err is not None:
                if self.progress:
                    self.progress.metrics.failed_requests += 1
                raise err

            try:
                data = resp.json()
            except Exception as exc:
                if self.progress:
                    self.progress.metrics.failed_requests += 1
                raise RecoverableRequestError(f"Invalid JSON from Comick ({resp.url}): {exc}") from exc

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

    async def search_comics(
        self,
        query: str,
        *,
        limit: Optional[int] = None,
        page: int = 1,
        include_alt_titles: bool = True,
    ) -> list[dict[str, Any]]:
        """Search Comick.dev titles by Korean, English, or romanized query."""
        params: dict[str, Any] = {
            "q": query,
            "limit": limit or self.config.search_limit,
            "page": page,
            "t": "true" if include_alt_titles else "false",
        }
        data = await self._get_json("/v1.0/search", params=params, context=f"comick.search[{query[:30]}]")
        if not isinstance(data, list):
            raise ApiSchemaChangedError(
                f"Expected JSON list from Comick /v1.0/search, got {type(data).__name__}"
            )
        return [item for item in data if isinstance(item, dict)]

    async def get_comic_detail(self, slug: str) -> Optional[dict[str, Any]]:
        """Retrieve optional detailed comic metadata (links, chapter counts, langList, alt titles).

        Gracefully returns None and trips a run-local circuit breaker if Comick gates `/comic/{slug}`
        behind HTTP 403 (e.g. Cloudflare challenge), never attempting to bypass access controls.
        """
        if not slug or self.detail_endpoints_blocked:
            return None
        try:
            data = await self._get_json(
                f"/comic/{slug}",
                allow_404=True,
                context=f"comick.detail[{slug}]",
            )
        except PermanentRequestError as exc:
            if exc.status_code == 403:
                self.detail_endpoints_blocked = True
                if not self._logged_detail_block:
                    self._logged_detail_block = True
                    logger.warning(
                        "Comick optional detail/chapter endpoints returned HTTP 403 (anti-bot/access gate). "
                        "Falling back cleanly to /v1.0/search metadata (titles, alt titles, last_chapter, status); "
                        "scanlation groups and external raw URL checks will be omitted for this run."
                    )
                return None
            raise
        if data is None:
            return None
        if not isinstance(data, dict):
            raise ApiSchemaChangedError(f"Expected JSON object from Comick /comic/{slug}")
        return data

    async def get_comic_chapters(
        self,
        hid: str,
        *,
        lang: Optional[str] = None,
        limit: int = 20,
        page: int = 1,
    ) -> Optional[dict[str, Any]]:
        """Retrieve optional latest chapters and scanlation groups for a Comick comic HID."""
        if not hid or self.detail_endpoints_blocked:
            return None
        params: dict[str, Any] = {"limit": limit, "page": page}
        if lang:
            params["lang"] = lang
        try:
            data = await self._get_json(
                f"/comic/{hid}/chapters",
                params=params,
                allow_404=True,
                context=f"comick.chapters[{hid}]",
            )
        except PermanentRequestError as exc:
            if exc.status_code == 403:
                self.detail_endpoints_blocked = True
                if not self._logged_detail_block:
                    self._logged_detail_block = True
                    logger.warning(
                        "Comick optional chapter endpoint returned HTTP 403 (anti-bot/access gate). "
                        "Using /v1.0/search chapter summary (last_chapter) without scanlation group lookup."
                    )
                return None
            raise
        if data is None:
            return None
        if not isinstance(data, dict):
            raise ApiSchemaChangedError(f"Expected JSON object from Comick /comic/{hid}/chapters")
        return data
