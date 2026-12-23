"""KakaoPage connector wrapping the proven BFF REST crawler into the unified PlatformConnector API."""

from __future__ import annotations

from copy import deepcopy
from typing import Optional

from src.core.config import AppConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.database.models import (
    Category,
    METRIC_KAKAO_VIEWS,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformTitle,
)
from src.kakao.client import KakaoPageClient
from src.kakao.crawler import KakaoPageCrawler
from src.platforms.base import PlatformConnector, PlatformCrawlOutcome

logger = get_logger("platforms.kakao_page")


def _platform_cat_to_kakao(cat: PlatformCategory) -> Category:
    meta = cat.metadata or {}
    cat_uid = meta.get("category_uid")
    sub_uid = meta.get("subcategory_uid")
    screen_uid = meta.get("screen_uid")
    if cat_uid is None or sub_uid is None:
        if ":" in cat.category_id:
            parts = cat.category_id.split(":", 1)
            cat_uid = int(parts[0]) if parts[0].isdigit() else 10
            sub_uid = int(parts[1]) if parts[1].isdigit() else 0
        else:
            cat_uid, sub_uid = 10, 0
    if screen_uid is None:
        screen_uid = {10: 82, 11: 84, 16: 80}.get(int(cat_uid), 82)
    return Category(
        category_id=cat.category_id,
        category_uid=int(cat_uid),
        subcategory_uid=int(sub_uid),
        screen_uid=int(screen_uid),
        category_name=cat.category_name,
        category_name_en=cat.category_name_en,
        parent_category_id=cat.parent_category_id,
        total_count_estimate=cat.total_count_estimate,
        is_root=cat.is_root,
    )


class KakaoPageConnector(PlatformConnector):
    """Independent KakaoPage connector exposing exact integer `kakao_views`."""

    platform_id = "kakao_page"
    display_name = "KakaoPage (카카오페이지)"
    report_filename = "kakao_titles.csv"
    default_popularity_metric_type = METRIC_KAKAO_VIEWS
    authentication_requirement = "None (public BFF REST endpoints)"

    def __init__(
        self,
        config: AppConfig,
        db: AnalyzerDatabase,
        *,
        progress: Optional[ProgressDisplay] = None,
        client: Optional[KakaoPageClient] = None,
    ) -> None:
        super().__init__(config, db, progress=progress)
        self._external_client = client

    def _effective_app_config(self) -> AppConfig:
        """Apply platform-level runtime overrides onto KakaoConfig without mutating global config."""
        cfg = deepcopy(self.config)
        rc = self.runtime_config
        cfg.kakao.pagination_concurrency = rc.concurrency
        cfg.kakao.detail_concurrency = rc.detail_concurrency
        cfg.kakao.requests_per_second = rc.requests_per_second
        cfg.kakao.burst_size = rc.burst_size
        cfg.kakao.timeout_seconds = rc.timeout_seconds
        cfg.kakao.max_retries = rc.max_retries
        cfg.kakao.fetch_all_details = rc.fetch_details
        if rc.max_pages_per_category is not None:
            cfg.kakao.max_pages_per_category = rc.max_pages_per_category
        return cfg

    async def check_availability(self) -> PlatformAvailabilityReport:
        avail = self.base_availability()
        avail.technical_limitations.append(
            "Filtered subcategories above ~5,000 items may hit a BFF offset cutoff; "
            "Webtoons automatically recover 100% via uncapped Webtoon ALL (10:0)."
        )
        try:
            cfg = self._effective_app_config()
            if self._external_client is not None:
                await self._external_client.get_subtab_list()
            else:
                async with KakaoPageClient(cfg.kakao, progress=self.progress) as client:
                    await client.get_subtab_list()
            avail.accessible = True
            avail.category_discovery_available = True
            avail.pagination_supported = True
            avail.title_extraction_available = True
            avail.popularity_extraction_available = True
            avail.status = "ok"
        except Exception as exc:
            avail.accessible = False
            avail.status = "unavailable"
            avail.errors.append(str(exc))
        return avail

    async def discover_categories(self) -> tuple[list[PlatformCategory], PlatformAvailabilityReport]:
        avail = self.base_availability()
        avail.technical_limitations.append(
            "Filtered subcategories above ~5,000 items may hit a BFF offset cutoff; "
            "Webtoons automatically recover 100% via uncapped Webtoon ALL (10:0)."
        )
        cfg = self._effective_app_config()
        try:
            crawler = KakaoPageCrawler(cfg, self.db, progress=self.progress, client=self._external_client)
            kakao_cats = await crawler.discover_and_store_categories()
            plat_cats = [c.to_platform_category(self.platform_id) for c in kakao_cats]
            await self.db.upsert_platform_categories(plat_cats)

            avail.accessible = True
            avail.category_discovery_available = True
            avail.pagination_supported = True
            avail.title_extraction_available = True
            avail.popularity_extraction_available = True
            avail.categories_discovered = len(plat_cats)
            avail.status = "ok"
            return plat_cats, avail
        except Exception as exc:
            logger.error(f"KakaoPage category discovery failed: {exc}")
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
        avail.technical_limitations.append(
            "Filtered subcategories above ~5,000 items may hit a BFF offset cutoff; "
            "Webtoons automatically recover 100% via uncapped Webtoon ALL (10:0)."
        )
        if not selected_categories:
            avail.status = "skipped"
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail)

        cfg = self._effective_app_config()
        try:
            crawler = KakaoPageCrawler(cfg, self.db, progress=self.progress, client=self._external_client)
            kakao_selected = [_platform_cat_to_kakao(c) for c in selected_categories]
            kakao_all = [_platform_cat_to_kakao(c) for c in all_categories]
            reports = await crawler.crawl_selected_categories(
                kakao_selected,
                all_categories=kakao_all,
                excluded_category_ids=excluded_category_ids,
                execution_id=execution_id,
                resume=resume,
                refresh_existing=refresh_existing,
            )
            for rep in reports:
                rep.platform = self.platform_id

            kakao_titles = await self.db.get_titles_for_execution(execution_id)
            plat_titles: list[PlatformTitle] = [t.to_platform_title(self.platform_id) for t in kakao_titles]
            await self.db.upsert_platform_titles(
                plat_titles,
                execution_id=execution_id,
                refresh_existing=refresh_existing,
            )

            avail.accessible = True
            avail.category_discovery_available = True
            avail.pagination_supported = True
            avail.title_extraction_available = True
            avail.popularity_extraction_available = True
            avail.titles_discovered = len(plat_titles)
            avail.pages_processed = sum(r.pages_processed for r in reports)
            avail.failed_pages = sum(len(r.failed_pages) for r in reports)
            avail.status = "degraded" if any(r.warnings or r.failed_pages for r in reports) else "ok"
            return PlatformCrawlOutcome(
                platform=self.platform_id,
                availability=avail,
                titles=plat_titles,
                category_integrity=reports,
            )
        except Exception as exc:
            logger.error(f"KakaoPage crawl failed: {exc}")
            avail.status = "failed"
            avail.errors.append(str(exc))
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail)
