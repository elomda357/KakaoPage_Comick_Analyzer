"""Naver Webtoon (comic.naver.com) live JSON API connector.

Exposes:
- Dynamic probing of live Naver Webtoon genres (`PURE`, `FANTASY`, `ACTION`, `DRAMA`, `DAILY`,
  `COMIC`, `THRILL`, `HISTORICAL`, `SPORTS`, `SENSIBILITY`) plus `WEEKDAY` (ongoing) & `FINISHED` (completed).
- Exact pagination (`page=1..totalPages`).
- Honest popularity metrics:
  * `naver_favorite_count` (`관심수` / subscriber favorites from `/api/article/list/info?titleId=...`) when detail enrichment is enabled.
  * `naver_popularity_rank` (exact position in `order=USER` popularity list) otherwise.
  * `star_score` preserved in `platform_metadata` — NEVER labeled as views (`viewCount` in Naver's list API is always 0).
"""

from __future__ import annotations

import asyncio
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
    METRIC_NAVER_FAVORITE_COUNT,
    METRIC_NAVER_POPULARITY_RANK,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformCrawlState,
    PlatformTitle,
)
from src.platforms.base import PlatformConnector, PlatformCrawlOutcome
from src.utils.normalization import clean_whitespace
from src.utils.retry import RecoverableRequestError, classify_http_status, retry_async

logger = get_logger("platforms.naver_webtoon")

NAVER_WEBTOON_BASE = "https://comic.naver.com"
NAVER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://comic.naver.com/webtoon",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

# Candidate Naver Webtoon genre codes verified dynamically against live `/api/webtoon/titlelist/genre`
_CANDIDATE_GENRES: list[tuple[str, str, str]] = [
    ("PURE", "로맨스", "Romance"),
    ("FANTASY", "판타지", "Fantasy"),
    ("ACTION", "액션", "Action"),
    ("DRAMA", "드라마", "Drama"),
    ("DAILY", "일상", "Slice of Life"),
    ("COMIC", "개그", "Comedy"),
    ("THRILL", "스릴러", "Thriller"),
    ("HISTORICAL", "무협/사극", "Martial Arts / Historical"),
    ("SPORTS", "스포츠", "Sports"),
    ("SENSIBILITY", "감성", "Sensibility / Drama"),
]


class NaverWebtoonConnector(PlatformConnector):
    """Independent connector for Naver Webtoon (`comic.naver.com`)."""

    platform_id = "naver_webtoon"
    display_name = "Naver Webtoon (네이버 웹툰)"
    report_filename = "naver_webtoon_titles.csv"
    default_popularity_metric_type = METRIC_NAVER_FAVORITE_COUNT
    authentication_requirement = "None (public JSON endpoints; 18+ age-restricted episode reading requires login)"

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
            base_url=NAVER_WEBTOON_BASE,
            headers=NAVER_HEADERS,
            timeout=httpx.Timeout(rc.timeout_seconds),
            follow_redirects=True,
            transport=self._transport,
        )

    async def _get_json(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        allow_404: bool = False,
        context: str = "naver_webtoon",
    ) -> Optional[dict[str, Any]]:
        rc = self.runtime_config

        async def _attempt() -> Optional[dict[str, Any]]:
            await self.rate_limiter.acquire()
            resp = await client.get(path, params=params)
            if allow_404 and resp.status_code == 404:
                return None
            if resp.status_code == 429:
                await self.rate_limiter.pause_for(5.0)
            err = classify_http_status(resp.status_code, str(resp.url), resp.headers.get("Retry-After"))
            if err is not None:
                if self.progress:
                    self.progress.metrics.failed_requests += 1
                raise err
            try:
                data = resp.json()
            except Exception as exc:
                raise RecoverableRequestError(f"Invalid JSON from Naver Webtoon ({resp.url}): {exc}") from exc
            if self.progress:
                self.progress.metrics.requests_completed += 1
            return data if isinstance(data, dict) else None

        return await retry_async(
            _attempt,
            max_retries=rc.max_retries,
            backoff_base=rc.retry_backoff_base,
            backoff_max=rc.retry_backoff_max,
            context=context,
        )

    def _limitations(self) -> list[str]:
        return [
            "Naver Webtoon list API sets viewCount=0 for public titles and does not expose lifetime view counts.",
            "Popularity uses exact subscriber/favorite count (favoriteCount / 관심수) via /api/article/list/info when fetch_details=true, "
            "or exact order=USER popularity rank (naver_popularity_rank) otherwise — never mislabeled as views.",
        ]

    async def check_availability(self) -> PlatformAvailabilityReport:
        avail = self.base_availability()
        avail.popularity_metric_type = (
            METRIC_NAVER_FAVORITE_COUNT if self.runtime_config.fetch_details else METRIC_NAVER_POPULARITY_RANK
        )
        avail.technical_limitations.extend(self._limitations())
        try:
            async with self._make_client() as client:
                data = await self._get_json(
                    client,
                    "/api/webtoon/titlelist/weekday",
                    params={"order": "USER"},
                    context="naver_webtoon.health",
                )
            if data and isinstance(data.get("titleListMap"), dict):
                avail.accessible = True
                avail.category_discovery_available = True
                avail.pagination_supported = True
                avail.title_extraction_available = True
                avail.popularity_extraction_available = True
                avail.status = "ok"
            else:
                avail.status = "degraded"
                avail.errors.append("Unexpected response schema from Naver Webtoon weekday API.")
        except Exception as exc:
            avail.accessible = False
            avail.status = "unavailable"
            avail.errors.append(str(exc))
        return avail

    async def discover_categories(self) -> tuple[list[PlatformCategory], PlatformAvailabilityReport]:
        avail = self.base_availability()
        avail.popularity_metric_type = (
            METRIC_NAVER_FAVORITE_COUNT if self.runtime_config.fetch_details else METRIC_NAVER_POPULARITY_RANK
        )
        avail.technical_limitations.extend(self._limitations())
        categories: list[PlatformCategory] = []

        try:
            async with self._make_client() as client:
                sem = asyncio.Semaphore(max(1, self.runtime_config.concurrency))

                async def _probe_genre(code: str, ko: str, en: str) -> Optional[PlatformCategory]:
                    async with sem:
                        data = await self._get_json(
                            client,
                            "/api/webtoon/titlelist/genre",
                            params={"genre": code, "page": 1, "order": "USER"},
                            allow_404=True,
                            context=f"naver_webtoon.genre_probe[{code}]",
                        )
                    if not data:
                        return None
                    tlist = data.get("titleList") or []
                    pinfo = data.get("pageInfo") or {}
                    total = pinfo.get("totalRows", len(tlist))
                    if not tlist and not total:
                        return None
                    return PlatformCategory(
                        platform=self.platform_id,
                        category_id=f"genre:{code}",
                        category_name=f"네이버 웹툰 - {ko}",
                        category_name_en=f"Naver Webtoon - {en}",
                        parent_category_id="all_genres",
                        total_count_estimate=int(total) if isinstance(total, int) else None,
                        is_root=False,
                        metadata={"kind": "genre", "genre_code": code, "total_pages": pinfo.get("totalPages")},
                    )

                genre_results = await asyncio.gather(*(_probe_genre(*g) for g in _CANDIDATE_GENRES))
                valid_genres = [c for c in genre_results if c is not None]
                total_genre_est = sum(c.total_count_estimate or 0 for c in valid_genres)
                if valid_genres:
                    categories.append(
                        PlatformCategory(
                            platform=self.platform_id,
                            category_id="all_genres",
                            category_name="네이버 웹툰 - 장르 전체",
                            category_name_en="Naver Webtoon - All Genres",
                            parent_category_id=None,
                            total_count_estimate=total_genre_est,
                            is_root=True,
                            metadata={"kind": "root"},
                        )
                    )
                    categories.extend(valid_genres)

                # Also probe Weekday (ongoing) and Finished (completed)
                wd = await self._get_json(
                    client, "/api/webtoon/titlelist/weekday", params={"order": "USER"}, context="naver_webtoon.weekday"
                )
                if wd and isinstance(wd.get("titleListMap"), dict):
                    wd_ids = {
                        item.get("titleId")
                        for day_list in wd["titleListMap"].values()
                        if isinstance(day_list, list)
                        for item in day_list
                        if isinstance(item, dict)
                    }
                    categories.append(
                        PlatformCategory(
                            platform=self.platform_id,
                            category_id="weekday:all",
                            category_name="네이버 웹툰 - 요일연재 전체",
                            category_name_en="Naver Webtoon - Ongoing Weekday",
                            parent_category_id=None,
                            total_count_estimate=len(wd_ids),
                            is_root=False,
                            metadata={"kind": "weekday"},
                        )
                    )

                fin = await self._get_json(
                    client,
                    "/api/webtoon/titlelist/finished",
                    params={"page": 1, "order": "USER"},
                    context="naver_webtoon.finished",
                )
                if fin and isinstance(fin.get("titleList"), list):
                    pinfo = fin.get("pageInfo") or {}
                    categories.append(
                        PlatformCategory(
                            platform=self.platform_id,
                            category_id="finished:all",
                            category_name="네이버 웹툰 - 완결 전체",
                            category_name_en="Naver Webtoon - Completed",
                            parent_category_id=None,
                            total_count_estimate=int(pinfo["totalRows"]) if isinstance(pinfo.get("totalRows"), int) else None,
                            is_root=False,
                            metadata={"kind": "finished", "total_pages": pinfo.get("totalPages")},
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
            logger.error(f"Naver Webtoon category discovery failed: {exc}")
            avail.accessible = False
            avail.status = "failed"
            avail.errors.append(str(exc))
            return [], avail

    def _parse_item(
        self,
        item: dict[str, Any],
        *,
        category: PlatformCategory,
        rank_position: int,
    ) -> Optional[PlatformTitle]:
        tid = item.get("titleId")
        tname = clean_whitespace(str(item.get("titleName") or ""))
        if tid is None or not tname:
            return None

        title_id = str(tid)
        author = clean_whitespace(str(item.get("author") or ""))
        star = item.get("starScore")
        star_rounded = round(float(star), 3) if isinstance(star, (int, float)) else None
        is_finished = bool(item.get("finish")) if item.get("finish") is not None else None
        age_grade = 19 if item.get("adult") else 0

        # Naver list API deliberately returns viewCount=0; record exact order=USER rank honestly!
        raw_display = f"#{rank_position}" + (f" (★{star_rounded:.2f})" if star_rounded is not None else "")
        return PlatformTitle(
            platform=self.platform_id,
            platform_title_id=title_id,
            korean_title=tname,
            title_url=f"{NAVER_WEBTOON_BASE}/webtoon/list?titleId={title_id}",
            category_id=category.category_id,
            category_name=category.category_name,
            category_name_en=category.category_name_en,
            authors=author,
            popularity_raw=str(rank_position),
            popularity_numeric=float(rank_position),
            popularity_metric_type=METRIC_NAVER_POPULARITY_RANK,
            popularity_display=raw_display,
            is_completed=is_finished,
            age_grade=age_grade,
            discovery_timestamp=datetime.now(timezone.utc).isoformat(),
            platform_metadata={
                "star_score": star_rounded,
                "order_user_rank": rank_position,
                "adult": bool(item.get("adult")),
                "rest": bool(item.get("rest")),
            },
            category_ids=[category.category_id],
            category_labels=[category.category_name],
        )

    async def _enrich_favorite_counts(
        self,
        client: httpx.AsyncClient,
        titles: list[PlatformTitle],
        *,
        execution_id: str,
    ) -> None:
        """Fetch exact Naver Webtoon subscriber/favorite counts (관심수) via /api/article/list/info."""
        if not titles or not self.runtime_config.fetch_details:
            return
        sem = asyncio.Semaphore(max(1, self.runtime_config.detail_concurrency))

        async def _enrich_one(t: PlatformTitle) -> None:
            async with sem:
                try:
                    info = await self._get_json(
                        client,
                        "/api/article/list/info",
                        params={"titleId": t.platform_title_id},
                        allow_404=True,
                        context=f"naver_webtoon.info[{t.platform_title_id}]",
                    )
                    if not info:
                        return
                    fav = info.get("favoriteCount")
                    if isinstance(fav, int) and fav >= 0:
                        t.popularity_raw = str(fav)
                        t.popularity_numeric = float(fav)
                        t.popularity_metric_type = METRIC_NAVER_FAVORITE_COUNT
                        t.popularity_display = f"{fav:,} 관심"
                        t.platform_metadata["favorite_count"] = fav
                    if isinstance(info.get("finished"), bool):
                        t.is_completed = info["finished"]
                    tags = [
                        str(tag.get("tagName")).strip()
                        for tag in (info.get("curationTagList") or [])
                        if isinstance(tag, dict) and tag.get("tagName")
                    ]
                    if tags:
                        t.platform_metadata["tags"] = tags[:12]
                except Exception as exc:
                    logger.warning(f"Naver Webtoon detail enrichment skipped for {t.platform_title_id}: {exc}")

        batch_size = 40
        for i in range(0, len(titles), batch_size):
            batch = titles[i : i + batch_size]
            await asyncio.gather(*(_enrich_one(t) for t in batch))
            await self.db.upsert_platform_titles(batch, execution_id=execution_id, refresh_existing=True)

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
        avail.popularity_metric_type = (
            METRIC_NAVER_FAVORITE_COUNT if self.runtime_config.fetch_details else METRIC_NAVER_POPULARITY_RANK
        )
        avail.categories_discovered = len(all_categories)
        avail.categories_selected = len(selected_categories)
        avail.technical_limitations.extend(self._limitations())

        if not selected_categories:
            avail.status = "skipped"
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail)

        rc = self.runtime_config
        reports: list[CategoryIntegrityReport] = []
        seen_ids: set[str] = set()
        collected_map: dict[str, PlatformTitle] = {}

        try:
            async with self._make_client() as client:
                for cat in selected_categories:
                    rep = CategoryIntegrityReport(
                        platform=self.platform_id,
                        category_id=cat.category_id,
                        category_name=cat.category_name,
                        expected_total=cat.total_count_estimate,
                    )
                    state = await self.db.get_platform_crawl_state(execution_id, self.platform_id, cat.category_id) if resume else None
                    if state and state.status == "completed":
                        rep.pages_processed = max(0, state.last_completed_page)
                        rep.pages_discovered = state.total_pages_discovered or rep.pages_processed
                        rep.unique_titles_collected = state.items_collected
                        reports.append(rep)
                        continue

                    kind = (cat.metadata or {}).get("kind") or (cat.category_id.split(":", 1)[0])
                    if kind == "weekday":
                        data = await self._get_json(
                            client, "/api/webtoon/titlelist/weekday", params={"order": "USER"}, context="naver_webtoon.weekday"
                        )
                        tmap = (data or {}).get("titleListMap") or {}
                        batch: list[PlatformTitle] = []
                        rank_counter = 0
                        for day_items in tmap.values():
                            if not isinstance(day_items, list):
                                continue
                            for idx, raw_item in enumerate(day_items, start=1):
                                rank_counter += 1
                                pt = self._parse_item(raw_item, category=cat, rank_position=idx)
                                if pt is None:
                                    continue
                                rep.raw_items_seen += 1
                                if pt.platform_title_id in seen_ids:
                                    rep.duplicates_skipped += 1
                                else:
                                    seen_ids.add(pt.platform_title_id)
                                    rep.unique_titles_collected += 1
                                    collected_map[pt.platform_title_id] = pt
                                batch.append(pt)
                        if batch:
                            await self.db.upsert_platform_titles(batch, execution_id=execution_id, refresh_existing=refresh_existing)
                        rep.pages_discovered = 1
                        rep.pages_processed = 1
                        await self.db.upsert_platform_crawl_state(
                            PlatformCrawlState(
                                execution_id=execution_id,
                                platform=self.platform_id,
                                category_id=cat.category_id,
                                current_page=1,
                                last_completed_page=1,
                                total_pages_discovered=1,
                                expected_total_items=len(seen_ids),
                                items_collected=rep.unique_titles_collected,
                                status="completed",
                            )
                        )
                        reports.append(rep)
                        continue

                    # Paginated endpoints: genre or finished (1-indexed!)
                    start_page = (state.last_completed_page + 1) if (state and state.last_completed_page >= 1) else 1
                    genre_code = (cat.metadata or {}).get("genre_code") or cat.category_id.split(":", 1)[-1]
                    endpoint = "/api/webtoon/titlelist/finished" if kind == "finished" else "/api/webtoon/titlelist/genre"

                    page = start_page
                    total_pages: Optional[int] = None
                    rank_offset = (start_page - 1) * (45 if kind == "finished" else 25)
                    while True:
                        if rc.max_pages_per_category is not None and (page - 1) >= rc.max_pages_per_category:
                            break
                        params: dict[str, Any] = {"page": page, "order": "USER"}
                        if kind != "finished":
                            params["genre"] = genre_code
                        try:
                            data = await self._get_json(
                                client, endpoint, params=params, context=f"naver_webtoon.{cat.category_id}[p={page}]"
                            )
                        except Exception as exc:
                            rep.failed_pages.append(page)
                            rep.warnings.append(f"Page {page} failed: {exc}")
                            break

                        if not data:
                            break
                        items = data.get("titleList") or []
                        pinfo = data.get("pageInfo") or {}
                        if total_pages is None:
                            total_pages = int(pinfo["totalPages"]) if isinstance(pinfo.get("totalPages"), int) else None
                            if isinstance(pinfo.get("totalRows"), int):
                                rep.expected_total = pinfo["totalRows"]
                            if total_pages:
                                rep.pages_discovered = (
                                    min(total_pages, rc.max_pages_per_category)
                                    if rc.max_pages_per_category
                                    else total_pages
                                )

                        if not items:
                            break

                        batch_titles: list[PlatformTitle] = []
                        for raw_item in items:
                            rank_offset += 1
                            pt = self._parse_item(raw_item, category=cat, rank_position=rank_offset)
                            if pt is None:
                                continue
                            rep.raw_items_seen += 1
                            if pt.platform_title_id in seen_ids:
                                rep.duplicates_skipped += 1
                            else:
                                seen_ids.add(pt.platform_title_id)
                                rep.unique_titles_collected += 1
                                collected_map[pt.platform_title_id] = pt
                            batch_titles.append(pt)

                        if batch_titles:
                            await self.db.upsert_platform_titles(
                                batch_titles, execution_id=execution_id, refresh_existing=refresh_existing
                            )
                        rep.pages_processed += 1
                        if self.progress:
                            self.progress.metrics.pages_processed += 1
                            self.progress.metrics.titles_discovered += len(batch_titles)
                            self.progress.refresh()

                        await self.db.upsert_platform_crawl_state(
                            PlatformCrawlState(
                                execution_id=execution_id,
                                platform=self.platform_id,
                                category_id=cat.category_id,
                                current_page=page + 1,
                                last_completed_page=page,
                                total_pages_discovered=rep.pages_discovered or page,
                                expected_total_items=rep.expected_total,
                                items_collected=rep.unique_titles_collected,
                                status="running",
                            )
                        )

                        if total_pages is not None and page >= total_pages:
                            break
                        page += 1

                    rep.status = "completed" if not rep.failed_pages else "completed_with_errors"
                    await self.db.upsert_platform_crawl_state(
                        PlatformCrawlState(
                            execution_id=execution_id,
                            platform=self.platform_id,
                            category_id=cat.category_id,
                            current_page=page,
                            last_completed_page=max(1, page - 1),
                            total_pages_discovered=rep.pages_discovered or rep.pages_processed,
                            expected_total_items=rep.expected_total,
                            items_collected=rep.unique_titles_collected,
                            status=rep.status,
                        )
                    )
                    reports.append(rep)

                # Optional enrichment for exact favoriteCount (관심수)
                if rc.fetch_details and collected_map:
                    await self._enrich_favorite_counts(
                        client, list(collected_map.values()), execution_id=execution_id
                    )

            stored = await self.db.get_platform_titles_for_execution(execution_id, platform=self.platform_id)
            avail.accessible = True
            avail.category_discovery_available = True
            avail.pagination_supported = True
            avail.title_extraction_available = True
            avail.popularity_extraction_available = True
            avail.titles_discovered = len(stored)
            avail.pages_processed = sum(r.pages_processed for r in reports)
            avail.failed_pages = sum(len(r.failed_pages) for r in reports)
            avail.status = "degraded" if avail.failed_pages else "ok"
            return PlatformCrawlOutcome(
                platform=self.platform_id,
                availability=avail,
                titles=stored,
                category_integrity=reports,
            )
        except Exception as exc:
            logger.error(f"Naver Webtoon crawl failed: {exc}")
            avail.status = "failed"
            avail.errors.append(str(exc))
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail, category_integrity=reports)
