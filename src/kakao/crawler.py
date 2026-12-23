"""High-level KakaoPage crawler orchestrator with uncapped fallback and detail enrichment."""

from __future__ import annotations

import asyncio
from typing import Optional

from src.core.config import AppConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.database.models import Category, CategoryIntegrityReport, KakaoTitle
from src.kakao.categories import discover_categories
from src.kakao.client import KakaoPageClient
from src.kakao.pagination import crawl_category_pages
from src.kakao.parser import enrich_title_from_overview

logger = get_logger("kakao.crawler")


class KakaoPageCrawler:
    """Coordinates dynamic category discovery, multi-category crawling, cutoff recovery, and detail enrichment."""

    def __init__(
        self,
        config: AppConfig,
        db: AnalyzerDatabase,
        *,
        progress: Optional[ProgressDisplay] = None,
        client: Optional[KakaoPageClient] = None,
    ) -> None:
        self.config = config
        self.db = db
        self.progress = progress
        self._external_client = client

    async def discover_and_store_categories(self) -> list[Category]:
        if self._external_client is not None:
            categories = await discover_categories(
                self._external_client,
                concurrency=self.config.kakao.category_concurrency,
            )
        else:
            async with KakaoPageClient(self.config.kakao, progress=self.progress) as client:
                categories = await discover_categories(
                    client,
                    concurrency=self.config.kakao.category_concurrency,
                )
        await self.db.upsert_categories(categories)
        return categories

    async def crawl_selected_categories(
        self,
        selected_categories: list[Category],
        *,
        all_categories: list[Category],
        excluded_category_ids: list[str],
        execution_id: str,
        resume: bool = True,
        refresh_existing: bool = True,
    ) -> list[CategoryIntegrityReport]:
        """Crawl all pages of selected categories with smart uncapped fallback and detail enrichment."""
        if not selected_categories:
            return []

        if self.progress:
            self.progress.metrics.set_phase("Crawling KakaoPage Categories")
            self.progress.metrics.total_categories_selected = len(selected_categories)
            self.progress.refresh(force=True)

        if self._external_client is not None:
            return await self._crawl_with_client(
                self._external_client,
                selected_categories=selected_categories,
                all_categories=all_categories,
                excluded_category_ids=excluded_category_ids,
                execution_id=execution_id,
                resume=resume,
                refresh_existing=refresh_existing,
            )

        async with KakaoPageClient(self.config.kakao, progress=self.progress) as client:
            return await self._crawl_with_client(
                client,
                selected_categories=selected_categories,
                all_categories=all_categories,
                excluded_category_ids=excluded_category_ids,
                execution_id=execution_id,
                resume=resume,
                refresh_existing=refresh_existing,
            )

    async def _crawl_with_client(
        self,
        client: KakaoPageClient,
        *,
        selected_categories: list[Category],
        all_categories: list[Category],
        excluded_category_ids: list[str],
        execution_id: str,
        resume: bool,
        refresh_existing: bool,
    ) -> list[CategoryIntegrityReport]:
        kcfg = self.config.kakao
        roots_by_uid: dict[int, Category] = {c.category_uid: c for c in all_categories if c.is_root}
        excluded_sub_uids_by_root: dict[int, set[int]] = {}
        for cid in excluded_category_ids:
            if ":" in cid:
                r_str, s_str = cid.split(":", 1)
                if r_str.isdigit() and s_str.isdigit() and int(s_str) != 0:
                    excluded_sub_uids_by_root.setdefault(int(r_str), set()).add(int(s_str))

        shared_seen: set[str] = set()
        cat_sem = asyncio.Semaphore(max(1, kcfg.category_concurrency))
        reports: list[CategoryIntegrityReport] = []

        async def _crawl_one(cat: Category) -> CategoryIntegrityReport:
            async with cat_sem:
                excl_subs = excluded_sub_uids_by_root.get(cat.category_uid) if cat.is_root else None
                rep = await crawl_category_pages(
                    client,
                    self.db,
                    category=cat,
                    execution_id=execution_id,
                    progress=self.progress,
                    resume=resume,
                    refresh_existing=refresh_existing,
                    exclude_subcategory_uids=excl_subs,
                    seen_kakao_ids=shared_seen,
                )

                # Recovery 1: If a non-Webtoon or capped category hit a server pagination cutoff,
                # supplement with PRODUCT_LATEST and is_complete=True slices (unless max_pages was bounded).
                if (
                    rep.server_cutoff_detected
                    and kcfg.enable_multi_slice_fallback
                    and kcfg.max_pages_per_category is None
                    and not (cat.category_uid == 10 and not cat.is_root and kcfg.enable_uncapped_webtoon_fallback)
                ):
                    rep.used_multi_slice_fallback = True
                    for slice_name, s_sort, s_comp in (
                        ("product_latest", "PRODUCT_LATEST", kcfg.completed_only),
                        ("completed_only", "UPDATE", True),
                    ):
                        if s_sort == kcfg.default_sort_type and s_comp == kcfg.completed_only:
                            continue
                        sub_rep = await crawl_category_pages(
                            client,
                            self.db,
                            category=cat,
                            execution_id=execution_id,
                            progress=self.progress,
                            resume=resume,
                            refresh_existing=refresh_existing,
                            sort_type=s_sort,
                            is_complete=s_comp,
                            checkpoint_category_id=f"{cat.category_id}__{slice_name}",
                            seen_kakao_ids=shared_seen,
                        )
                        rep.unique_titles_collected += sub_rep.unique_titles_collected
                        rep.duplicates_skipped += sub_rep.duplicates_skipped
                        rep.pages_processed += sub_rep.pages_processed

                if self.progress:
                    self.progress.metrics.categories_completed += 1
                    self.progress.refresh(force=True)
                return rep

        reports = list(await asyncio.gather(*(_crawl_one(c) for c in selected_categories)))

        # Recovery 2: Uncapped Webtoon ALL (10:0) fallback for any Webtoon subcategory that hit server cutoff!
        # Doing ONE shared scan of 10:0 recovers ALL capped Webtoon subcategories (e.g. Romance 6,224) at 100%.
        capped_webtoon_cats = [
            c
            for c, r in zip(selected_categories, reports)
            if c.category_uid == 10 and not c.is_root and r.server_cutoff_detected
        ]
        if (
            capped_webtoon_cats
            and kcfg.enable_uncapped_webtoon_fallback
            and kcfg.max_pages_per_category is None
            and 10 in roots_by_uid
        ):
            target_sub_uids = {c.subcategory_uid for c in capped_webtoon_cats}
            logger.info(
                f"Triggering uncapped Webtoon ALL (10:0) recovery scan for subcategories {sorted(target_sub_uids)}"
            )
            fallback_rep = await crawl_category_pages(
                client,
                self.db,
                category=roots_by_uid[10],
                execution_id=execution_id,
                progress=self.progress,
                resume=resume,
                refresh_existing=refresh_existing,
                filter_subcategory_uids=target_sub_uids,
                checkpoint_category_id="10:0__uncapped_recovery",
                seen_kakao_ids=shared_seen,
            )
            for c, r in zip(selected_categories, reports):
                if c in capped_webtoon_cats:
                    r.used_uncapped_fallback = True
                    if not fallback_rep.server_cutoff_detected and not fallback_rep.failed_pages:
                        r.status = "completed"
                        r.warnings.append(
                            f"Recovered remaining items beyond subcategory cutoff via uncapped Webtoon ALL (10:0) scan "
                            f"(+{fallback_rep.unique_titles_collected} unique titles)."
                        )

        # Step 3: Optional detail enrichment (missing view counts or full detail mode)
        await self._enrich_details(client, execution_id=execution_id)
        return reports

    async def _enrich_details(self, client: KakaoPageClient, *, execution_id: str) -> None:
        kcfg = self.config.kakao
        if not kcfg.fetch_details_for_missing_views and not kcfg.fetch_all_details:
            return

        if kcfg.fetch_all_details:
            targets = await self.db.get_titles_for_execution(execution_id)
        else:
            targets = await self.db.get_titles_missing_views(execution_id)

        if not targets:
            return

        logger.info(f"Fetching KakaoPage detail overviews for {len(targets)} titles")
        if self.progress:
            self.progress.metrics.set_phase("Enriching KakaoPage Title Details")
            self.progress.refresh(force=True)

        sem = asyncio.Semaphore(max(1, kcfg.detail_concurrency))
        enriched: list[KakaoTitle] = []

        async def _fetch_one(title: KakaoTitle) -> Optional[KakaoTitle]:
            async with sem:
                try:
                    overview = await client.get_content_overview(title.kakao_id)
                    return enrich_title_from_overview(title, overview)
                except Exception as exc:
                    logger.warning(f"Failed detail enrichment for kakao_id={title.kakao_id}: {exc}")
                    return None

        batch_size = 50
        for i in range(0, len(targets), batch_size):
            batch = targets[i : i + batch_size]
            res = await asyncio.gather(*(_fetch_one(t) for t in batch))
            ok = [t for t in res if t is not None]
            if ok:
                enriched.extend(ok)
                await self.db.upsert_titles(ok, execution_id=execution_id, refresh_existing=True)
            if self.progress:
                self.progress.refresh()
