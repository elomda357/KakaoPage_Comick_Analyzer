"""MrBlue (www.mrblue.com) live SSR HTML connector for Webtoons & Comics.

Exposes:
- Dynamic genre discovery directly from `/webtoon/genre/all` and `/comic/list`.
- Clean pagination:
  * Webtoon genres: `/webtoon/genre/{slug}/{page}` (100 items on page 1, 20/page thereafter until empty).
  * Comic genres: `/comic/list?genre={GENRE}&genreIds={ID}&page={page}` (120 items/page until empty).
- Exact Korean view counts (`<span class="view">640.4만</span>`, `263.1만`, `3.9천`) parsed via
  our Korean popularity parser and stored strictly as `mrblue_views`.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

import httpx
from bs4 import BeautifulSoup

from src.core.config import AppConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.core.rate_limiter import AsyncRateLimiter
from src.database.database import AnalyzerDatabase
from src.database.models import (
    CategoryIntegrityReport,
    METRIC_MRBLUE_VIEWS,
    METRIC_UNAVAILABLE,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformCrawlState,
    PlatformTitle,
)
from src.kakao.popularity import parse_view_count
from src.platforms.base import PlatformConnector, PlatformCrawlOutcome
from src.utils.normalization import clean_whitespace
from src.utils.retry import classify_http_status, retry_async

logger = get_logger("platforms.mrblue")

MRBLUE_BASE = "https://www.mrblue.com"
MRBLUE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.mrblue.com/",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}

_MRBLUE_EN_MAP = {
    "all": "All",
    "bl": "BL",
    "gl": "GL",
    "romance": "Romance",
    "erotic": "Adult / Erotic",
    "action": "Action",
    "drama": "Drama",
    "fantasy": "Fantasy",
    "action-fantasy": "Action / Fantasy",
    "heroism": "Martial Arts",
    "adult": "Adult",
}


class MrBlueConnector(PlatformConnector):
    """Independent connector for MrBlue (`www.mrblue.com`)."""

    platform_id = "mrblue"
    display_name = "MrBlue (미스터블루)"
    report_filename = "mrblue_titles.csv"
    default_popularity_metric_type = METRIC_MRBLUE_VIEWS
    authentication_requirement = "None for catalog metadata/views (19+ adult cover thumbnails require login)"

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
            base_url=MRBLUE_BASE,
            headers=MRBLUE_HEADERS,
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
        context: str = "mrblue",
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
            "MrBlue exposes Korean abbreviated view counts (e.g. '640.4만', '263.1만', '3.9천') on catalog cards, rounded to one decimal place for large counts.",
            "19+ adult thumbnails display placeholders without login, while title names, authors, IDs, URLs, and view counts remain publicly accessible.",
        ]

    @staticmethod
    def parse_webtoon_genres(html: str) -> list[tuple[str, str]]:
        """Discover `(slug, korean_name)` pairs from `/webtoon/genre/all` HTML."""
        soup = BeautifulSoup(html, "lxml")
        seen: set[str] = set()
        out: list[tuple[str, str]] = []
        for a in soup.select("a[href^='/webtoon/genre/']"):
            href = a.get("href", "").strip()
            slug = href.split("/webtoon/genre/", 1)[-1].split("/", 1)[0].split("?", 1)[0].strip()
            name = clean_whitespace(a.get_text())
            if not slug or slug == "all" or not name or name == "장르" or slug in seen:
                continue
            seen.add(slug)
            out.append((slug, name))
        return out

    @staticmethod
    def parse_comic_genres(html: str) -> list[tuple[str, str, str]]:
        """Discover `(genre_param, genre_ids, korean_name)` tuples from `/comic/list` HTML."""
        soup = BeautifulSoup(html, "lxml")
        seen: set[str] = set()
        out: list[tuple[str, str, str]] = []
        for a in soup.select("a[href^='/comic/list?']"):
            href = a.get("href", "")
            qs = parse_qs(urlparse(href).query)
            genre_param = (qs.get("genre") or [""])[0].strip()
            genre_ids = (qs.get("genreIds") or [""])[0].strip()
            name = clean_whitespace(a.get_text())
            key = f"{genre_param}:{genre_ids}"
            if genre_param and name and key not in seen:
                seen.add(key)
                out.append((genre_param, genre_ids, name))
        return out

    @staticmethod
    def parse_work_cards(html: str, *, category: PlatformCategory) -> list[PlatformTitle]:
        """Parse all `li[data-pid]` cards from a MrBlue webtoon or comic listing page."""
        soup = BeautifulSoup(html, "lxml")
        results: list[PlatformTitle] = []
        seen_on_page: set[str] = set()

        for li in soup.select("li[data-pid]"):
            pid = (li.get("data-pid") or "").strip()
            if not pid or pid in seen_on_page:
                continue
            seen_on_page.add(pid)

            tit_a = (
                li.select_one("span.tit a")
                or li.select_one("a[title]")
                or li.select_one("a[href^='/webtoon/'], a[href^='/comic/']")
            )
            if tit_a is None:
                continue
            korean_title = clean_whitespace(tit_a.get("title") or tit_a.get_text())
            if not korean_title:
                img_el = li.select_one("img[alt]")
                if img_el is not None:
                    korean_title = clean_whitespace(img_el.get("alt") or "")
            if not korean_title:
                continue

            href = (tit_a.get("href") or "").strip()
            if href.startswith("/"):
                title_url = f"{MRBLUE_BASE}{href}"
            elif href.startswith("http"):
                title_url = href
            else:
                prefix = "webtoon" if pid.startswith("wt_") else "comic"
                title_url = f"{MRBLUE_BASE}/{prefix}/{pid}"

            authors = ", ".join(
                clean_whitespace(a.get_text())
                for a in li.select("a[href^='/author']")
                if clean_whitespace(a.get_text())
            )

            # Extract Korean view count ONLY from span.view
            view_el = li.select_one("span.view")
            vc_raw: Optional[str] = None
            vc_int: Optional[int] = None
            if view_el is not None:
                raw_text = clean_whitespace(view_el.get_text())
                vc_raw, vc_int = parse_view_count(raw_text)

            is_adult = bool(li.select_one(".ico-label-19, .adultmark"))
            card_text = li.get_text(" ", strip=True)
            is_completed = True if "완결" in card_text else None

            results.append(
                PlatformTitle(
                    platform="mrblue",
                    platform_title_id=pid,
                    korean_title=korean_title,
                    title_url=title_url,
                    category_id=category.category_id,
                    category_name=category.category_name,
                    category_name_en=category.category_name_en,
                    authors=authors,
                    popularity_raw=vc_raw,
                    popularity_numeric=float(vc_int) if vc_int is not None else None,
                    popularity_metric_type=METRIC_MRBLUE_VIEWS if vc_int is not None else METRIC_UNAVAILABLE,
                    popularity_display=vc_raw,
                    is_completed=is_completed,
                    age_grade=19 if is_adult else 0,
                    discovery_timestamp=datetime.now(timezone.utc).isoformat(),
                    platform_metadata={"section": li.get("data-section") or ("WT" if pid.startswith("wt_") else "CM")},
                    category_ids=[category.category_id],
                    category_labels=[category.category_name],
                )
            )
        return results

    async def check_availability(self) -> PlatformAvailabilityReport:
        avail = self.base_availability()
        avail.technical_limitations.extend(self._limitations())
        try:
            async with self._make_client() as client:
                html = await self._get_html(client, "/webtoon/genre/all", context="mrblue.health")
            if "data-pid=" in html:
                avail.accessible = True
                avail.category_discovery_available = True
                avail.pagination_supported = True
                avail.title_extraction_available = True
                avail.popularity_extraction_available = True
                avail.status = "ok"
            else:
                avail.status = "degraded"
                avail.errors.append("MrBlue HTML did not contain work cards (data-pid).")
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
                wt_html = await self._get_html(client, "/webtoon/genre/all", context="mrblue.discover_webtoon")
                categories.append(
                    PlatformCategory(
                        platform=self.platform_id,
                        category_id="webtoon:all",
                        category_name="미스터블루 웹툰 - 전체",
                        category_name_en="MrBlue Webtoon - All",
                        parent_category_id=None,
                        is_root=True,
                        metadata={"kind": "webtoon", "slug": "all"},
                    )
                )
                for slug, ko_name in self.parse_webtoon_genres(wt_html):
                    en = _MRBLUE_EN_MAP.get(slug.lower(), slug.title())
                    categories.append(
                        PlatformCategory(
                            platform=self.platform_id,
                            category_id=f"webtoon:{slug}",
                            category_name=f"미스터블루 웹툰 - {ko_name}",
                            category_name_en=f"MrBlue Webtoon - {en}",
                            parent_category_id="webtoon:all",
                            is_root=False,
                            metadata={"kind": "webtoon", "slug": slug},
                        )
                    )

                cm_html = await self._get_html(client, "/comic/list", context="mrblue.discover_comic")
                comic_genres = self.parse_comic_genres(cm_html)
                if comic_genres:
                    categories.append(
                        PlatformCategory(
                            platform=self.platform_id,
                            category_id="comic:all",
                            category_name="미스터블루 만화 - 전체",
                            category_name_en="MrBlue Comics - All",
                            parent_category_id=None,
                            is_root=True,
                            metadata={"kind": "comic", "genre": "", "genreIds": ""},
                        )
                    )
                    for gparam, gids, ko_name in comic_genres:
                        en = _MRBLUE_EN_MAP.get(gparam.lower(), gparam.title())
                        cid = f"comic:{gparam}:{gids}" if gids else f"comic:{gparam}"
                        categories.append(
                            PlatformCategory(
                                platform=self.platform_id,
                                category_id=cid,
                                category_name=f"미스터블루 만화 - {ko_name}",
                                category_name_en=f"MrBlue Comics - {en} ({ko_name})",
                                parent_category_id="comic:all",
                                is_root=False,
                                metadata={"kind": "comic", "genre": gparam, "genreIds": gids},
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
            logger.error(f"MrBlue category discovery failed: {exc}")
            avail.accessible = False
            avail.status = "failed"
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
                    kind = meta.get("kind") or ("webtoon" if cat.category_id.startswith("webtoon:") else "comic")
                    page = (state.last_completed_page + 1) if (state and state.last_completed_page >= 1) else 1
                    prev_page_ids: set[str] = set()

                    while True:
                        if rc.max_pages_per_category is not None and (page - 1) >= rc.max_pages_per_category:
                            break
                        try:
                            if kind == "webtoon":
                                slug = meta.get("slug") or cat.category_id.split(":", 1)[-1]
                                path = f"/webtoon/genre/{slug}/{page}"
                                html = await self._get_html(client, path, context=f"mrblue.wt[{slug} p={page}]")
                            else:
                                params: dict[str, Any] = {"page": page}
                                if meta.get("genre"):
                                    params["genre"] = meta["genre"]
                                if meta.get("genreIds"):
                                    params["genreIds"] = meta["genreIds"]
                                html = await self._get_html(
                                    client, "/comic/list", params=params, context=f"mrblue.cm[{cat.category_id} p={page}]"
                                )
                        except Exception as exc:
                            rep.failed_pages.append(page)
                            rep.warnings.append(f"Page {page} failed: {exc}")
                            break

                        parsed = self.parse_work_cards(html, category=cat)
                        page_ids = {t.platform_title_id for t in parsed}
                        if not parsed or (prev_page_ids and page_ids.issubset(prev_page_ids)):
                            break
                        prev_page_ids = page_ids

                        for pt in parsed:
                            rep.raw_items_seen += 1
                            if pt.platform_title_id in seen_ids:
                                rep.duplicates_skipped += 1
                            else:
                                seen_ids.add(pt.platform_title_id)
                                rep.unique_titles_collected += 1

                        await self.db.upsert_platform_titles(
                            parsed, execution_id=execution_id, refresh_existing=refresh_existing
                        )
                        rep.pages_processed += 1
                        rep.pages_discovered = max(rep.pages_discovered, page)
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
                                total_pages_discovered=rep.pages_discovered,
                                items_collected=rep.unique_titles_collected,
                                status="running",
                            )
                        )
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
            avail.failed_pages = sum(len(r.failed_pages) for r in reports)
            avail.status = "degraded" if avail.failed_pages else "ok"
            return PlatformCrawlOutcome(
                platform=self.platform_id,
                availability=avail,
                titles=stored,
                category_integrity=reports,
            )
        except Exception as exc:
            logger.error(f"MrBlue crawl failed: {exc}")
            avail.status = "failed"
            avail.errors.append(str(exc))
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail, category_integrity=reports)
