"""Fault-isolated parallel multi-platform discovery, deduplication, Comick comparison, and export pipeline."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from src.comick.client import ComickClient
from src.comick.search import ComickComparator
from src.core.checkpoint import CheckpointManager
from src.core.config import AppConfig
from src.core.logger import attach_execution_log, detach_handler, get_logger
from src.core.progress import ProgressDisplay, ProgressMetrics
from src.database.database import AnalyzerDatabase
from src.database.models import (
    CategoryIntegrityReport,
    ComickResult,
    CrossPlatformMatch,
    ExecutionRecord,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformTitle,
)
from src.export.multi_export import generate_multi_platform_reports
from src.matching.deduplicator import CrossPlatformDeduplicator
from src.platforms import PlatformRegistry, get_default_registry
from src.platforms.base import PlatformConnector, PlatformCrawlOutcome, resolve_platform_category_selection

logger = get_logger("multi_pipeline")


@dataclass
class MultiPlatformResult:
    execution: ExecutionRecord
    output_dir: Path
    resumed: bool
    enabled_platforms: list[str]
    availability_reports: dict[str, PlatformAvailabilityReport]
    selected_categories_by_platform: dict[str, list[PlatformCategory]]
    excluded_categories_by_platform: dict[str, list[str]]
    titles: list[PlatformTitle]
    cross_platform_matches: list[CrossPlatformMatch]
    comick_results: dict[str, ComickResult]
    category_integrity: list[CategoryIntegrityReport]
    summary: dict[str, Any] = field(default_factory=dict)


class MultiPlatformPipeline:
    """Orchestrates parallel discovery across any subset of registered Korean platforms.

    Key guarantees:
    - Independent concurrency, rate limits, checkpoints, and error handling per platform.
    - A failure or anti-bot block on one platform (e.g. RIDI Cloudflare 403) NEVER aborts others.
    - Cross-platform duplicate detection creates unified `work_id`s while preserving every source listing.
    - Comick comparison deduplicates queries across platforms via `work_id` + normalized title cache.
    """

    def __init__(
        self,
        config: AppConfig,
        *,
        registry: Optional[PlatformRegistry] = None,
        connector_overrides: Optional[dict[str, PlatformConnector]] = None,
        comick_client: Optional[ComickClient] = None,
    ) -> None:
        self.config = config
        self.config.ensure_directories()
        self.db = AnalyzerDatabase(self.config.paths.resolve_database_path())
        self.checkpoint = CheckpointManager(self.db, self.config)
        self.registry = registry or get_default_registry()
        self._connector_overrides = connector_overrides or {}
        self._comick_client = comick_client

    async def __aenter__(self) -> "MultiPlatformPipeline":
        await self.db.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.db.close()

    def _get_connector(self, platform_id: str, progress: Optional[ProgressDisplay] = None) -> PlatformConnector:
        if platform_id in self._connector_overrides:
            return self._connector_overrides[platform_id]
        return self.registry.create(platform_id, self.config, self.db, progress=progress)

    async def discover_all_categories(
        self,
        platform_ids: Optional[list[str]] = None,
    ) -> tuple[dict[str, list[PlatformCategory]], dict[str, PlatformAvailabilityReport]]:
        """Discover categories across all requested/enabled platforms in parallel with fault isolation."""
        targets = platform_ids or [
            pid for pid in self.registry.list_platform_ids() if self.config.get_platform_config(pid).enabled
        ]

        async def _discover_one(pid: str) -> tuple[str, list[PlatformCategory], PlatformAvailabilityReport]:
            try:
                conn = self._get_connector(pid)
                cats, avail = await conn.discover_categories()
                return pid, cats, avail
            except Exception as exc:
                logger.error(f"Unhandled error discovering categories for platform '{pid}': {exc}")
                rep = PlatformAvailabilityReport(
                    platform=pid,
                    display_name=self.config.get_platform_config(pid).display_name or pid,
                    enabled=True,
                    accessible=False,
                    status="failed",
                    errors=[str(exc)],
                )
                return pid, [], rep

        results = await asyncio.gather(*(_discover_one(pid) for pid in targets))
        cats_by_plat: dict[str, list[PlatformCategory]] = {}
        avail_by_plat: dict[str, PlatformAvailabilityReport] = {}
        for pid, cats, avail in results:
            cats_by_plat[pid] = cats
            avail_by_plat[pid] = avail
        return cats_by_plat, avail_by_plat

    async def run(
        self,
        *,
        enabled_platforms: Optional[list[str]] = None,
        all_categories_by_platform: Optional[dict[str, list[PlatformCategory]]] = None,
        initial_availability: Optional[dict[str, PlatformAvailabilityReport]] = None,
        include_by_platform: Optional[dict[str, list[str]]] = None,
        exclude_by_platform: Optional[dict[str, list[str]]] = None,
        select_all_platforms: bool = False,
        select_all_for_platforms: Optional[set[str]] = None,
        fresh: bool = False,
        skip_crawl: bool = False,
        skip_comick: bool = False,
        use_rich_live: bool = True,
        progress_callback: Optional[Callable[[ProgressMetrics], None]] = None,
    ) -> MultiPlatformResult:
        """Execute full parallel multi-platform discovery -> dedup -> Comick -> reports."""
        target_platforms = enabled_platforms or [
            pid for pid in self.registry.list_platform_ids() if self.config.get_platform_config(pid).enabled
        ]
        if not target_platforms:
            raise ValueError("No platforms enabled. Enable at least one platform to run.")

        availability_reports: dict[str, PlatformAvailabilityReport] = dict(initial_availability or {})
        if all_categories_by_platform is None:
            all_categories_by_platform, discovered_avail = await self.discover_all_categories(target_platforms)
            availability_reports.update(discovered_avail)

        # Resolve per-platform include/exclude category selections cleanly
        selected_by_plat: dict[str, list[PlatformCategory]] = {}
        excluded_by_plat: dict[str, list[str]] = {}
        inc_map = include_by_platform or {}
        exc_map = exclude_by_platform or {}
        all_for = select_all_for_platforms or set()

        for pid in target_platforms:
            pcats = all_categories_by_platform.get(pid, [])
            resolved, norm_exc = resolve_platform_category_selection(
                pcats,
                include_ids=inc_map.get(pid),
                exclude_ids=exc_map.get(pid),
                select_all=(select_all_platforms or pid in all_for),
            )
            selected_by_plat[pid] = resolved
            excluded_by_plat[pid] = norm_exc

        flat_selected = [c.qualified_id for plist in selected_by_plat.values() for c in plist]
        flat_excluded = [f"{pid}::{cid}" for pid, cids in excluded_by_plat.items() for cid in cids]

        execution, output_dir, resumed = await self.checkpoint.start_or_resume_execution(
            selected_categories=flat_selected or [f"{p}::NONE" for p in target_platforms],
            excluded_categories=flat_excluded,
            resume=self.config.execution.resume and not fresh,
            fresh=fresh,
        )

        exec_log_handler = attach_execution_log(
            output_dir / "logs.txt",
            level=self.config.execution.log_level,
        )
        progress = ProgressDisplay(
            enabled=use_rich_live or (progress_callback is not None),
            use_rich_live=use_rich_live,
            callback=progress_callback,
        )

        all_integrity: list[CategoryIntegrityReport] = []
        extra_notes: list[str] = []
        titles: list[PlatformTitle] = []
        cross_matches: list[CrossPlatformMatch] = []
        comick_results: dict[str, ComickResult] = {}

        try:
            with progress:
                if not skip_crawl:
                    progress.metrics.set_phase(f"Crawling {len(target_platforms)} Platforms in Parallel")
                    progress.metrics.total_categories_selected = len(flat_selected)
                    progress.refresh(force=True)

                    async def _crawl_platform(pid: str) -> PlatformCrawlOutcome:
                        sel = selected_by_plat.get(pid, [])
                        all_c = all_categories_by_platform.get(pid, [])
                        excl = excluded_by_plat.get(pid, [])
                        prev_avail = availability_reports.get(pid)

                        if not sel:
                            if prev_avail and not prev_avail.accessible:
                                return PlatformCrawlOutcome(platform=pid, availability=prev_avail)
                            rep = prev_avail or self._get_connector(pid, progress=progress).base_availability()
                            rep.status = "skipped"
                            return PlatformCrawlOutcome(platform=pid, availability=rep)

                        try:
                            connector = self._get_connector(pid, progress=progress)
                            return await connector.crawl_categories(
                                sel,
                                all_categories=all_c,
                                excluded_category_ids=excl,
                                execution_id=execution.execution_id,
                                resume=self.config.execution.resume and not fresh,
                                refresh_existing=True,
                            )
                        except Exception as exc:
                            # Fault isolation: log & capture failure without affecting any other platform!
                            logger.error(f"Platform '{pid}' crashed during crawl (isolated): {exc}")
                            fail_rep = PlatformAvailabilityReport(
                                platform=pid,
                                display_name=self.config.get_platform_config(pid).display_name or pid,
                                enabled=True,
                                accessible=False,
                                status="failed",
                                errors=[str(exc)],
                            )
                            return PlatformCrawlOutcome(platform=pid, availability=fail_rep)

                    outcomes = await asyncio.gather(*(_crawl_platform(pid) for pid in target_platforms))
                    for out in outcomes:
                        availability_reports[out.platform] = out.availability
                        all_integrity.extend(out.category_integrity)
                        progress.metrics.categories_completed += len(selected_by_plat.get(out.platform, []))
                    progress.refresh(force=True)

                # Load all persisted platform titles for this execution
                titles = await self.db.get_platform_titles_for_execution(
                    None if skip_crawl else execution.execution_id
                )
                # Filter to enabled platforms when skip_crawl=True
                if skip_crawl:
                    titles = [t for t in titles if t.platform in set(target_platforms)]

                # Cross-platform duplicate detection (preserving EVERY source record!)
                progress.metrics.set_phase("Running Cross-Platform Duplicate Detection")
                progress.refresh(force=True)
                deduper = CrossPlatformDeduplicator(self.config.deduplication)
                dedup_out = deduper.deduplicate(titles)
                titles = dedup_out.titles
                cross_matches = dedup_out.all_matches
                if titles:
                    await self.db.upsert_platform_titles(
                        titles, execution_id=execution.execution_id, refresh_existing=True
                    )
                if cross_matches:
                    await self.db.save_cross_platform_matches(execution.execution_id, cross_matches)

                progress.metrics.unique_titles = dedup_out.unified_work_count
                progress.refresh(force=True)

                # Deduplicated Comick comparison across all enabled platforms
                if not skip_comick and titles:
                    comparator = ComickComparator(
                        self.config,
                        self.db,
                        progress=progress,
                        client=self._comick_client,
                    )
                    comick_results = await comparator.compare_platform_titles(
                        titles,
                        refresh=self.config.execution.refresh_comick,
                        compare_new_only=self.config.execution.compare_new_only,
                    )
                    if comparator.detail_enrichment_restricted:
                        extra_notes.append(
                            "Comick optional detail/chapter endpoints (/comic/{slug}, /chapters) returned HTTP 403 "
                            "(Cloudflare protection); matching used /v1.0/search directly and scanlation groups were omitted."
                        )
                elif titles:
                    comick_results = await self.db.get_comick_results_map([t.global_key for t in titles])

                progress.metrics.set_phase("Exporting Multi-Platform Reports")
                progress.refresh(force=True)

            summary = generate_multi_platform_reports(
                output_dir,
                execution=execution,
                config=self.config,
                enabled_platforms=target_platforms,
                selected_categories_by_platform=selected_by_plat,
                excluded_categories_by_platform=excluded_by_plat,
                titles=titles,
                comick_map=comick_results,
                availability_reports=availability_reports,
                category_integrity=all_integrity,
                cross_platform_matches=cross_matches,
                registry=self.registry,
                resumed=resumed,
                metrics_snapshot=progress.metrics.to_dict(),
                extra_integrity_notes=extra_notes,
            )

            status = "completed_with_warnings" if summary["integrity_report"]["warnings"] else "completed"
            notes = "; ".join(summary["integrity_report"]["warnings"][:5]) or None
            await self.checkpoint.finalize_execution(
                execution.execution_id,
                total_titles=len(titles),
                status=status,
                notes=notes,
            )
            execution.status = status
            execution.total_titles = len(titles)
            execution.end_time = self.config.now().isoformat()

            return MultiPlatformResult(
                execution=execution,
                output_dir=output_dir,
                resumed=resumed,
                enabled_platforms=target_platforms,
                availability_reports=availability_reports,
                selected_categories_by_platform=selected_by_plat,
                excluded_categories_by_platform=excluded_by_plat,
                titles=titles,
                cross_platform_matches=cross_matches,
                comick_results=comick_results,
                category_integrity=all_integrity,
                summary=summary,
            )
        except KeyboardInterrupt:
            await self.checkpoint.finalize_execution(
                execution.execution_id,
                total_titles=len(titles),
                status="interrupted",
                notes="Interrupted by user; checkpoints preserved.",
            )
            raise
        except Exception as exc:
            await self.checkpoint.finalize_execution(
                execution.execution_id,
                total_titles=len(titles),
                status="failed",
                notes=str(exc),
            )
            raise
        finally:
            detach_handler(exec_log_handler)
