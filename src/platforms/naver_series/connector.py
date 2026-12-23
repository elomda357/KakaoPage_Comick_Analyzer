"""Naver Series (series.naver.com) live SSR HTML connector for Comics & Novels.

Exposes:
- Dynamic genre discovery directly from `/comic/categoryProductList.series` and `/novel/categoryProductList.series`.
- 1-indexed pagination (`page=1..N`, 25 items/page) sorted by `orderTypeCode=sale` (인기순).
- Honest popularity metrics:
  * `naver_series_sales_rank` (1-based sales/popularity rank in `orderTypeCode=sale`) + `star_score` in metadata.
  * Optional `naver_series_downloads` (e.g., `6,043만` -> 60,430,000) when `fetch_details=true` parses `detail.series?productNo=...`.
  * NEVER mislabels sales rank or download counts as fake KakaoPage views.
"""

from __future__ import annotations

import asyncio
import math
import re
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from bs4 import BeautifulSoup

from src.core.config import AppConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.core.rate_limiter import AsyncRateLimiter
from src.database.database import AnalyzerDatabase
from src.database.models import (
    CategoryIntegrityReport,
    METRIC_NAVER_SERIES_DOWNLOADS,
    METRIC_NAVER_SERIES_SALES_RANK,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformCrawlState,
    PlatformTitle,
)
from src.kakao.popularity import parse_view_count
from src.platforms.base import PlatformConnector, PlatformCrawlOutcome
from src.utils.normalization import clean_whitespace
from src.utils.retry import classify_http_status, retry_async

logger = get_logger("platforms.naver_series")

NAVER_SERIES_BASE = "https://series.naver.com"
SERIES_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://series.naver.com/comic/home.series",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

_SERIES_EN_MAP = {
    "전체": "All",
    "순정": "Romance / Shoujo",
    "드라마": "Drama",
    "소년": "Action / Shounen",
    "무협": "Martial Arts",
    "BL": "BL",
    "로맨스": "Romance",
    "로판": "Romance Fantasy",
    "판타지": "Fantasy",
    "현판": "Modern Fantasy",
    "미스터리": "Mystery",
    "라이트노벨": "Light Novel",
}

_PRODUCT_NO_RE = re.compile(r"productNo=(\d+)")
_GENRE_CODE_RE = re.compile(r"genreCode=(\d+)")
_TOTAL_COUNT_RE = re.compile(r"총\s*<[^>]*>([\d,]+)<|([\d,]+)\s*작품")
_DETAIL_COUNT_RE = re.compile(r"(\d[\d,\.]*\s*[억만천])")


class NaverSeriesConnector(PlatformConnector):
    """Independent connector for Naver Series (`series.naver.com`)."""

    platform_id = "naver_series"
    display_name = "Naver Series (네이버 시리즈)"
    report_filename = "naver_series_titles.csv"
    default_popularity_metric_type = METRIC_NAVER_SERIES_SALES_RANK
    authentication_requirement = "None (public HTML catalog; adult 19+ titles may require Naver login)"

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
            base_url=NAVER_SERIES_BASE,
            headers=SERIES_HEADERS,
            timeout=httpx.Timeout(rc.timeout_seconds),
            follow_redirects=True,
            transport=self._transport,
        )

    async def _get_html(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        context: str = "naver_series",
    ) -> str:
        rc = self.runtime_config

        async def _attempt() -> str:
            await self.rate_limiter.acquire()
            resp = await client.get(path, params=params)
            if resp.status_code == 429:
                await self.rate_limiter.pause_for(5.0)
            err = classify_http_status(resp.status_code, str(resp.url), resp.headers.get("Retry-After"))
            if err is not None:
                if self.progress:
                    self.progress.metrics.failed_requests += 1
                raise err
            if self.progress:
                self.progress.metrics.requests_completed += 1
            return resp.text

        return await retry_async(
            _attempt,
            max_retries=rc.max_retries,
            backoff_base=rc.retry_backoff_base,
            backoff_max=rc.retry_backoff_max,
            context=context,
        )

    def _limitations(self) -> list[str]:
        return [
            "Naver Series catalog listing pages expose sales-order popularity rank (orderTypeCode=sale) and star ratings, not raw view counts.",
            "Exact download/interest figures (e.g. '6,043만') are only exposed on individual product detail pages (enable fetch_details=true to extract as naver_series_downloads).",
        ]

    @staticmethod
    def parse_genre_links(html: str, section: str) -> list[tuple[str, str]]:
        """Extract unique `(genreCode, korean_name)` pairs from Naver Series category HTML."""
        soup = BeautifulSoup(html, "lxml")
        seen: set[str] = set()
        out: list[tuple[str, str]] = []
        for a in soup.select(f"a[href*='/{section}/categoryProductList.series']"):
            href = a.get("href", "")
            if "genreCode=" not in href or "orderTypeCode=" in href or "page=" in href:
                continue
            m = _GENRE_CODE_RE.search(href)
            name = clean_whitespace(a.get_text())
            if m and name and m.group(1) not in seen:
                seen.add(m.group(1))
                out.append((m.group(1), name))
        return out

    @staticmethod
    def parse_total_count(html: str) -> Optional[int]:
        m = _TOTAL_COUNT_RE.search(html)
        if not m:
            return None
        raw = m.group(1) or m.group(2)
        if not raw:
            return None
        try:
            return int(raw.replace(",", ""))
        except ValueError:
            return None

    @staticmethod
    def parse_listing_cards(
        html: str,
        *,
        section: str,
        category: PlatformCategory,
        rank_start: int,
    ) -> tuple[list[PlatformTitle], bool]:
        """Parse Naver Series product cards from HTML. Returns `(titles, has_next_page)`."""
        soup = BeautifulSoup(html, "lxml")
        titles: list[PlatformTitle] = []
        seen_on_page: set[str] = set()
        rank = rank_start

        for ul in soup.select("ul.lst_thum"):
            for li in ul.find_all("li", recursive=False):
                link = li.select_one(f"a[href*='/{section}/detail.series?productNo=']")
                if link is None:
                    continue
                href = link.get("href", "")
                pm = _PRODUCT_NO_RE.search(href)
                if not pm:
                    continue
                prod_no = pm.group(1)
                if prod_no in seen_on_page:
                    continue
                seen_on_page.add(prod_no)

                strong = link.find("strong")
                raw_title = (strong.get_text() if strong else "") or link.get("title") or ""
                korean_title = clean_whitespace(raw_title)
                if not korean_title:
                    continue

                authors = ", ".join(
                    clean_whitespace(a.get_text())
                    for a in li.select("p.writer span.author")
                    if clean_whitespace(a.get_text())
                )
                score_el = li.select_one("em.score_num")
                star_score: Optional[float] = None
                if score_el:
                    try:
                        star_score = float(score_el.get_text(strip=True))
                    except ValueError:
                        pass

                rank += 1
                display_pop = f"#{rank}" + (f" (★{star_score:.1f})" if star_score is not None else "")
                is_completed = True if "완결" in li.get_text() else None

                titles.append(
                    PlatformTitle(
                        platform="naver_series",
                        platform_title_id=prod_no,
                        korean_title=korean_title,
                        title_url=f"{NAVER_SERIES_BASE}/{section}/detail.series?productNo={prod_no}",
                        category_id=category.category_id,
                        category_name=category.category_name,
                        category_name_en=category.category_name_en,
                        authors=authors,
                        popularity_raw=str(rank),
                        popularity_numeric=float(rank),
                        popularity_metric_type=METRIC_NAVER_SERIES_SALES_RANK,
                        popularity_display=display_pop,
                        is_completed=is_completed,
                        discovery_timestamp=datetime.now(timezone.utc).isoformat(),
                        platform_metadata={
                            "section": section,
                            "star_score": star_score,
                            "sales_rank": rank,
                        },
                        category_ids=[category.category_id],
                        category_labels=[category.category_name],
                    )
                )

        # Detect whether a next page exists in pagination bar
        pagenate = soup.select_one("div.pagenate, .pagenate")
        has_next = False
        if pagenate:
            if pagenate.select_one("a.next") is not None:
                has_next = True
            else:
                strong_cur = pagenate.select_one("strong")
                if strong_cur and strong_cur.get_text(strip=True).isdigit():
                    cur_num = int(strong_cur.get_text(strip=True))
                    for a in pagenate.select("a"):
                        txt = a.get_text(strip=True)
                        if txt.isdigit() and int(txt) > cur_num:
                            has_next = True
                            break
                        if "다음" in txt:
                            has_next = True
                            break
        return titles, has_next

    async def check_availability(self) -> PlatformAvailabilityReport:
        avail = self.base_availability()
        avail.popularity_metric_type = (
            METRIC_NAVER_SERIES_DOWNLOADS if self.runtime_config.fetch_details else METRIC_NAVER_SERIES_SALES_RANK
        )
        avail.technical_limitations.extend(self._limitations())
        try:
            async with self._make_client() as client:
                html = await self._get_html(
                    client,
                    "/comic/categoryProductList.series",
                    params={"categoryTypeCode": "all", "page": 1},
                    context="naver_series.health",
                )
            if "productNo=" in html:
                avail.accessible = True
                avail.category_discovery_available = True
                avail.pagination_supported = True
                avail.title_extraction_available = True
                avail.popularity_extraction_available = True
                avail.status = "ok"
            else:
                avail.status = "degraded"
                avail.errors.append("Naver Series HTML did not contain product listings.")
        except Exception as exc:
            avail.accessible = False
            avail.status = "unavailable"
            avail.errors.append(str(exc))
        return avail

    async def discover_categories(self) -> tuple[list[PlatformCategory], PlatformAvailabilityReport]:
        avail = self.base_availability()
        avail.popularity_metric_type = (
            METRIC_NAVER_SERIES_DOWNLOADS if self.runtime_config.fetch_details else METRIC_NAVER_SERIES_SALES_RANK
        )
        avail.technical_limitations.extend(self._limitations())
        categories: list[PlatformCategory] = []

        try:
            async with self._make_client() as client:
                for section, sec_ko, sec_en in (("comic", "만화", "Comics"), ("novel", "웹소설", "Web Novels")):
                    html = await self._get_html(
                        client,
                        f"/{section}/categoryProductList.series",
                        params={"categoryTypeCode": "all", "orderTypeCode": "sale", "page": 1},
                        context=f"naver_series.discover[{section}]",
                    )
                    root_id = f"{section}:all"
                    root_tot = self.parse_total_count(html)
                    categories.append(
                        PlatformCategory(
                            platform=self.platform_id,
                            category_id=root_id,
                            category_name=f"네이버 시리즈 {sec_ko} - 전체",
                            category_name_en=f"Naver Series {sec_en} - All",
                            parent_category_id=None,
                            total_count_estimate=root_tot,
                            is_root=True,
                            metadata={"section": section, "category_type": "all"},
                        )
                    )
                    for gcode, gname in self.parse_genre_links(html, section):
                        gen_en = _SERIES_EN_MAP.get(gname, "")
                        categories.append(
                            PlatformCategory(
                                platform=self.platform_id,
                                category_id=f"{section}:{gcode}",
                                category_name=f"네이버 시리즈 {sec_ko} - {gname}",
                                category_name_en=f"Naver Series {sec_en} - {gen_en}" if gen_en else f"Naver Series {sec_en}",
                                parent_category_id=root_id,
                                total_count_estimate=None,
                                is_root=False,
                                metadata={"section": section, "category_type": "genre", "genre_code": gcode},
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
            logger.error(f"Naver Series category discovery failed: {exc}")
            avail.accessible = False
            avail.status = "failed"
            avail.errors.append(str(exc))
            return [], avail

    async def _enrich_downloads(
        self, client: httpx.AsyncClient, titles: list[PlatformTitle], *, execution_id: str
    ) -> None:
        if not titles or not self.runtime_config.fetch_details:
            return
        sem = asyncio.Semaphore(max(1, self.runtime_config.detail_concurrency))

        async def _fetch_detail(t: PlatformTitle) -> None:
            section = (t.platform_metadata or {}).get("section", "comic")
            async with sem:
                try:
                    html = await self._get_html(
                        client,
                        f"/{section}/detail.series",
                        params={"productNo": t.platform_title_id},
                        context=f"naver_series.detail[{t.platform_title_id}]",
                    )
                    soup = BeautifulSoup(html, "lxml")
                    head = soup.select_one("div.end_head")
                    if head:
                        # Look for primary download/interest figure (e.g. "6,043만")
                        m = _DETAIL_COUNT_RE.search(head.get_text(" ", strip=True))
                        if m:
                            raw_txt, num_val = parse_view_count(m.group(1))
                            if num_val is not None:
                                t.popularity_raw = raw_txt
                                t.popularity_numeric = float(num_val)
                                t.popularity_metric_type = METRIC_NAVER_SERIES_DOWNLOADS
                                t.popularity_display = f"{raw_txt} (다운로드/관심)"
                                t.platform_metadata["downloads_raw"] = raw_txt
                                t.platform_metadata["downloads_numeric"] = num_val
                except Exception as exc:
                    logger.warning(f"Naver Series detail skipped for {t.platform_title_id}: {exc}")

        for i in range(0, len(titles), 30):
            batch = titles[i : i + 30]
            await asyncio.gather(*(_fetch_detail(t) for t in batch))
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
            METRIC_NAVER_SERIES_DOWNLOADS if self.runtime_config.fetch_details else METRIC_NAVER_SERIES_SALES_RANK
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
                    state = (
                        await self.db.get_platform_crawl_state(execution_id, self.platform_id, cat.category_id)
                        if resume
                        else None
                    )
                    if state and state.status == "completed":
                        rep.pages_processed = max(0, state.last_completed_page)
                        rep.pages_discovered = state.total_pages_discovered or rep.pages_processed
                        rep.unique_titles_collected = state.items_collected
                        reports.append(rep)
                        continue

                    meta = cat.metadata or {}
                    section = meta.get("section") or cat.category_id.split(":", 1)[0]
                    cat_type = meta.get("category_type") or ("all" if cat.category_id.endswith(":all") else "genre")
                    genre_code = meta.get("genre_code") or (cat.category_id.split(":", 1)[1] if ":" in cat.category_id else "")

                    start_page = (state.last_completed_page + 1) if (state and state.last_completed_page >= 1) else 1
                    page = start_page
                    rank_cursor = (start_page - 1) * 25
                    prev_page_ids: set[str] = set()

                    while True:
                        if rc.max_pages_per_category is not None and (page - 1) >= rc.max_pages_per_category:
                            break
                        params: dict[str, Any] = {
                            "categoryTypeCode": cat_type,
                            "orderTypeCode": "sale",
                            "page": page,
                        }
                        if cat_type == "genre" and genre_code:
                            params["genreCode"] = genre_code

                        try:
                            html = await self._get_html(
                                client,
                                f"/{section}/categoryProductList.series",
                                params=params,
                                context=f"naver_series.{cat.category_id}[p={page}]",
                            )
                        except Exception as exc:
                            rep.failed_pages.append(page)
                            rep.warnings.append(f"Page {page} failed: {exc}")
                            break

                        if page == start_page and rep.expected_total is None:
                            tot = self.parse_total_count(html)
                            if tot is not None:
                                rep.expected_total = tot
                                exp_pages = math.ceil(tot / 25)
                                rep.pages_discovered = (
                                    min(exp_pages, rc.max_pages_per_category)
                                    if rc.max_pages_per_category
                                    else exp_pages
                                )

                        parsed, has_next = self.parse_listing_cards(
                            html, section=section, category=cat, rank_start=rank_cursor
                        )
                        page_ids = {t.platform_title_id for t in parsed}
                        if not parsed or (prev_page_ids and page_ids == prev_page_ids):
                            break
                        prev_page_ids = page_ids
                        rank_cursor += len(parsed)

                        for pt in parsed:
                            rep.raw_items_seen += 1
                            if pt.platform_title_id in seen_ids:
                                rep.duplicates_skipped += 1
                            else:
                                seen_ids.add(pt.platform_title_id)
                                rep.unique_titles_collected += 1
                                collected_map[pt.platform_title_id] = pt

                        await self.db.upsert_platform_titles(
                            parsed, execution_id=execution_id, refresh_existing=refresh_existing
                        )
                        rep.pages_processed += 1
                        if self.progress:
                            self.progress.metrics.pages_processed += 1
                            self.progress.metrics.titles_discovered += len(parsed)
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

                        if not has_next:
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

                if rc.fetch_details and collected_map:
                    await self._enrich_downloads(client, list(collected_map.values()), execution_id=execution_id)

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
            logger.error(f"Naver Series crawl failed: {exc}")
            avail.status = "failed"
            avail.errors.append(str(exc))
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail, category_integrity=reports)
