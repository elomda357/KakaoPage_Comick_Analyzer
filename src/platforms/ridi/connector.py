"""RIDI (ridibooks.com) platform connector with honest Cloudflare detection and strict metric typing.

Live technical reality (verified 2026-12-23):
- Public automated HTTP requests to `ridibooks.com`, `api.ridibooks.com`, and `book-api.ridibooks.com`
  currently encounter Cloudflare anti-bot protection (`HTTP 403 Just a moment...`).
- Per project security and integrity rules, this connector NEVER attempts to bypass Cloudflare or
  solve anti-bot challenges, and NEVER invents data or endpoints.
- When blocked by HTTP 403, it immediately records honest availability diagnostics so all other
  enabled platforms continue uninterrupted.
- When accessible (authorized environment or test fixtures), it extracts RIDI categories & books
  with strictly labeled `ridi_review_count` or `ridi_bestseller_rank` — NEVER labeled as views.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from src.core.config import AppConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.core.rate_limiter import AsyncRateLimiter
from src.database.database import AnalyzerDatabase
from src.database.models import (
    CategoryIntegrityReport,
    METRIC_RIDI_BESTSELLER_RANK,
    METRIC_RIDI_REVIEW_COUNT,
    METRIC_UNAVAILABLE,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformCrawlState,
    PlatformTitle,
)
from src.platforms.base import PlatformConnector, PlatformCrawlOutcome
from src.utils.normalization import clean_whitespace

logger = get_logger("platforms.ridi")

RIDI_API_BASE = "https://api.ridibooks.com"
RIDI_WEB_BASE = "https://ridibooks.com"
RIDI_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://ridibooks.com/",
    "Accept": "application/json, text/html, */*",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

_RIDI_SECTION_PROBES = [
    ("1600", "리디 웹툰 - 전체", "RIDI Webtoon - All"),
    ("1650", "리디 웹툰 - 로맨스/로판", "RIDI Webtoon - Romance / RoFan"),
    ("1651", "리디 웹툰 - 판타지/액션", "RIDI Webtoon - Fantasy / Action"),
    ("1652", "리디 웹툰 - BL", "RIDI Webtoon - BL"),
    ("1601", "리디 만화 - 전체", "RIDI Comics - All"),
]


def _is_cloudflare_gate(resp: httpx.Response) -> bool:
    if resp.status_code not in (403, 503):
        return False
    body = resp.text[:1200].lower()
    return (
        "just a moment" in body
        or "cf-mitigated" in {k.lower() for k in resp.headers.keys()}
        or "cloudflare" in body
        or "challenge-platform" in body
    )


class RidiConnector(PlatformConnector):
    """Independent RIDI (Ridi Books) connector preserving strict review/rank metric types."""

    platform_id = "ridi"
    display_name = "RIDI (리디북스)"
    report_filename = "ridi_titles.csv"
    default_popularity_metric_type = METRIC_RIDI_REVIEW_COUNT
    authentication_requirement = (
        "Cloudflare anti-bot challenge (HTTP 403) blocks unauthenticated automated HTTP; "
        "19+ works additionally require RIDI login."
    )

    def __init__(
        self,
        config: AppConfig,
        db: AnalyzerDatabase,
        *,
        progress: Optional[ProgressDisplay] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        super().__init__(config, db, progress=progress)
        self._transport = transport
        rc = self.runtime_config
        self.rate_limiter = AsyncRateLimiter(rc.requests_per_second, rc.burst_size)

    def _make_client(self) -> httpx.AsyncClient:
        rc = self.runtime_config
        return httpx.AsyncClient(
            base_url=RIDI_API_BASE,
            headers=RIDI_HEADERS,
            timeout=httpx.Timeout(rc.timeout_seconds),
            follow_redirects=True,
            transport=self._transport,
        )

    def _limitations(self) -> list[str]:
        return [
            "RIDI (ridibooks.com / api.ridibooks.com) protects public routes behind Cloudflare anti-bot checks (HTTP 403); "
            "this analyzer never attempts to bypass anti-bot gates.",
            "RIDI does not publish raw view counts; when accessible, popularity is recorded strictly as "
            "ridi_review_count (buyer rating/review count) or ridi_bestseller_rank — never labeled as views.",
        ]

    @staticmethod
    def parse_book_item(
        item: dict[str, Any],
        *,
        category: PlatformCategory,
        rank_position: int,
    ) -> Optional[PlatformTitle]:
        """Parse a RIDI book JSON record into PlatformTitle without mislabeling metrics as views."""
        book = item.get("book") if isinstance(item.get("book"), dict) else item
        if not isinstance(book, dict):
            return None
        bid = book.get("book_id") or book.get("b_id") or book.get("id")
        title = clean_whitespace(str(book.get("title") or book.get("series_title") or ""))
        if bid is None or not title:
            return None
        bid_str = str(bid)

        authors_raw = book.get("authors") or []
        if isinstance(authors_raw, list):
            authors = ", ".join(
                clean_whitespace(str(a.get("name") if isinstance(a, dict) else a))
                for a in authors_raw
                if a
            )
        else:
            authors = clean_whitespace(str(authors_raw))

        rating_info = book.get("rating") if isinstance(book.get("rating"), dict) else {}
        review_count = (
            rating_info.get("buyer_rating_count")
            or rating_info.get("rating_count")
            or book.get("review_count")
        )
        rating_score = rating_info.get("buyer_rating_score") or rating_info.get("rating_score")

        if isinstance(review_count, int) and review_count >= 0:
            pop_raw = str(review_count)
            pop_num: Optional[float] = float(review_count)
            pop_type = METRIC_RIDI_REVIEW_COUNT
            pop_disp = f"{review_count:,} reviews" + (f" (★{rating_score})" if rating_score else "")
        elif rank_position > 0:
            pop_raw = str(rank_position)
            pop_num = float(rank_position)
            pop_type = METRIC_RIDI_BESTSELLER_RANK
            pop_disp = f"#{rank_position} bestseller"
        else:
            pop_raw, pop_num, pop_type, pop_disp = None, None, METRIC_UNAVAILABLE, None

        return PlatformTitle(
            platform="ridi",
            platform_title_id=bid_str,
            korean_title=title,
            title_url=f"{RIDI_WEB_BASE}/books/{bid_str}",
            category_id=category.category_id,
            category_name=category.category_name,
            category_name_en=category.category_name_en,
            authors=authors,
            popularity_raw=pop_raw,
            popularity_numeric=pop_num,
            popularity_metric_type=pop_type,
            popularity_display=pop_disp,
            is_completed=bool(book.get("is_completed")) if book.get("is_completed") is not None else None,
            age_grade=19 if book.get("is_adult_only") else 0,
            discovery_timestamp=datetime.now(timezone.utc).isoformat(),
            platform_metadata={
                "rating_score": rating_score,
                "review_count": review_count,
                "bestseller_rank": rank_position,
            },
            category_ids=[category.category_id],
            category_labels=[category.category_name],
        )

    async def check_availability(self) -> PlatformAvailabilityReport:
        avail = self.base_availability()
        avail.technical_limitations.extend(self._limitations())
        try:
            async with self._make_client() as client:
                await self.rate_limiter.acquire()
                resp = await client.get("/v2/bestsellers", params={"category_includes": "1600", "limit": 1, "offset": 0})
            if _is_cloudflare_gate(resp):
                avail.accessible = False
                avail.status = "unavailable"
                avail.errors.append(
                    f"Blocked by Cloudflare anti-bot challenge (HTTP {resp.status_code}) on api.ridibooks.com."
                )
                return avail
            if resp.status_code == 200:
                avail.accessible = True
                avail.category_discovery_available = True
                avail.pagination_supported = True
                avail.title_extraction_available = True
                avail.popularity_extraction_available = True
                avail.status = "ok"
            else:
                avail.accessible = False
                avail.status = "unavailable"
                avail.errors.append(f"HTTP {resp.status_code} from api.ridibooks.com")
        except Exception as exc:
            avail.accessible = False
            avail.status = "unavailable"
            avail.errors.append(str(exc))
        return avail

    async def discover_categories(self) -> tuple[list[PlatformCategory], PlatformAvailabilityReport]:
        avail = self.base_availability()
        avail.technical_limitations.extend(self._limitations())
        categories: list[PlatformCategory] = []

        try:
            async with self._make_client() as client:
                for cat_id, ko_name, en_name in _RIDI_SECTION_PROBES:
                    await self.rate_limiter.acquire()
                    resp = await client.get(
                        "/v2/bestsellers",
                        params={"category_includes": cat_id, "limit": 1, "offset": 0},
                    )
                    if _is_cloudflare_gate(resp):
                        avail.accessible = False
                        avail.status = "unavailable"
                        avail.errors.append(
                            f"RIDI blocked by Cloudflare anti-bot protection (HTTP {resp.status_code}); "
                            "cannot discover categories without authorized/un-gated access."
                        )
                        logger.warning(avail.errors[-1])
                        return [], avail
                    if resp.status_code != 200:
                        continue
                    data = resp.json()
                    items = ((data.get("data") or {}).get("items")) if isinstance(data, dict) else []
                    total = ((data.get("data") or {}).get("total_count")) if isinstance(data, dict) else None
                    if items or total:
                        categories.append(
                            PlatformCategory(
                                platform=self.platform_id,
                                category_id=cat_id,
                                category_name=ko_name,
                                category_name_en=en_name,
                                total_count_estimate=int(total) if isinstance(total, int) else None,
                                is_root=(cat_id == "1600"),
                            )
                        )

            await self.db.upsert_platform_categories(categories)
            avail.accessible = True
            avail.category_discovery_available = bool(categories)
            avail.pagination_supported = True
            avail.title_extraction_available = True
            avail.popularity_extraction_available = True
            avail.categories_discovered = len(categories)
            avail.status = "ok"
            return categories, avail
        except Exception as exc:
            logger.error(f"RIDI category discovery failed: {exc}")
            avail.accessible = False
            avail.status = "unavailable"
            avail.errors.append(str(exc))
            return [], avail

    async def crawl_categories(
        self,
        selected_categories: list[PlatformCategory],
        *,
        all_categories: list[PlatformCategory],
        excluded_category_ids: list[str],
        execution_id: str,
        resume: bool = True,
        refresh_existing: bool = True,
    ) -> PlatformCrawlOutcome:
        avail = self.base_availability()
        avail.categories_discovered = len(all_categories)
        avail.categories_selected = len(selected_categories)
        avail.technical_limitations.extend(self._limitations())
        if not selected_categories:
            avail.status = "skipped"
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail)

        rc = self.runtime_config
        reports: list[CategoryIntegrityReport] = []
        seen_ids: set[str] = set()
        page_size = 60

        try:
            async with self._make_client() as client:
                for cat in selected_categories:
                    rep = CategoryIntegrityReport(
                        platform=self.platform_id,
                        category_id=cat.category_id,
                        category_name=cat.category_name,
                        expected_total=cat.total_count_estimate,
                    )
                    state = (
                        await self.db.get_platform_crawl_state(execution_id, self.platform_id, cat.category_id)
                        if resume
                        else None
                    )
                    if state and state.status == "completed":
                        reports.append(rep)
                        continue

                    page = (state.last_completed_page + 1) if (state and state.last_completed_page >= 0) else 0
                    rank_cursor = page * page_size
                    while True:
                        if rc.max_pages_per_category is not None and page >= rc.max_pages_per_category:
                            break
                        await self.rate_limiter.acquire()
                        resp = await client.get(
                            "/v2/bestsellers",
                            params={"category_includes": cat.category_id, "limit": page_size, "offset": page * page_size},
                        )
                        if _is_cloudflare_gate(resp):
                            msg = f"RIDI blocked by Cloudflare anti-bot challenge (HTTP {resp.status_code})."
                            avail.accessible = False
                            avail.status = "unavailable"
                            avail.errors.append(msg)
                            rep.status = "unavailable"
                            rep.warnings.append(msg)
                            reports.append(rep)
                            return PlatformCrawlOutcome(
                                platform=self.platform_id, availability=avail, category_integrity=reports
                            )
                        if resp.status_code != 200:
                            rep.failed_pages.append(page)
                            rep.warnings.append(f"HTTP {resp.status_code} on page {page}")
                            break

                        data = resp.json()
                        items = ((data.get("data") or {}).get("items")) if isinstance(data, dict) else []
                        if not items:
                            break

                        parsed: list[PlatformTitle] = []
                        for item in items:
                            rank_cursor += 1
                            pt = self.parse_book_item(item, category=cat, rank_position=rank_cursor)
                            if pt is None:
                                continue
                            rep.raw_items_seen += 1
                            if pt.platform_title_id in seen_ids:
                                rep.duplicates_skipped += 1
                            else:
                                seen_ids.add(pt.platform_title_id)
                                rep.unique_titles_collected += 1
                            parsed.append(pt)

                        if parsed:
                            await self.db.upsert_platform_titles(
                                parsed, execution_id=execution_id, refresh_existing=refresh_existing
                            )
                        rep.pages_processed += 1
                        rep.pages_discovered = max(rep.pages_discovered, page + 1)
                        await self.db.upsert_platform_crawl_state(
                            PlatformCrawlState(
                                execution_id=execution_id,
                                platform=self.platform_id,
                                category_id=cat.category_id,
                                current_page=page + 1,
                                last_completed_page=page,
                                total_pages_discovered=rep.pages_discovered,
                                items_collected=rep.unique_titles_collected,
                                status="running",
                            )
                        )
                        if len(items) < page_size:
                            break
                        page += 1

                    rep.status = "completed" if not rep.failed_pages else "completed_with_errors"
                    await self.db.upsert_platform_crawl_state(
                        PlatformCrawlState(
                            execution_id=execution_id,
                            platform=self.platform_id,
                            category_id=cat.category_id,
                            current_page=page + 1,
                            last_completed_page=max(0, page),
                            total_pages_discovered=rep.pages_discovered or rep.pages_processed,
                            items_collected=rep.unique_titles_collected,
                            status=rep.status,
                        )
                    )
                    reports.append(rep)

            stored = await self.db.get_platform_titles_for_execution(execution_id, platform=self.platform_id)
            avail.accessible = True
            avail.category_discovery_available = True
            avail.pagination_supported = True
            avail.title_extraction_available = True
            avail.popularity_extraction_available = True
            avail.titles_discovered = len(stored)
            avail.pages_processed = sum(r.pages_processed for r in reports)
            avail.status = "ok"
            return PlatformCrawlOutcome(
                platform=self.platform_id,
                availability=avail,
                titles=stored,
                category_integrity=reports,
            )
        except Exception as exc:
            logger.error(f"RIDI crawl failed: {exc}")
            avail.accessible = False
            avail.status = "unavailable"
            avail.errors.append(str(exc))
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail, category_integrity=reports)
