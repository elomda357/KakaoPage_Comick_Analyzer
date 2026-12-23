"""Shared end-to-end execution pipeline used identically by CLI (local/remote) and Google Colab."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from src.comick.client import ComickClient
from src.comick.search import ComickComparator
from src.core.checkpoint import CheckpointManager
from src.core.config import AppConfig
from src.core.logger import attach_execution_log, detach_handler, get_logger
from src.core.progress import ProgressDisplay, ProgressMetrics
from src.database.database import AnalyzerDatabase
from src.database.models import Category, CategoryIntegrityReport, ComickResult, ExecutionRecord, KakaoTitle
from src.export.reports import export_combined_historical_dataset, generate_full_execution_reports
from src.kakao.categories import resolve_category_selection
from src.kakao.client import KakaoPageClient
from src.kakao.crawler import KakaoPageCrawler

logger = get_logger("pipeline")


@dataclass
class PipelineResult:
    execution: ExecutionRecord
    output_dir: Path
    resumed: bool
    selected_categories: list[Category]
    excluded_category_ids: list[str]
    titles: list[KakaoTitle]
    comick_results: dict[str, ComickResult]
    category_integrity: list[CategoryIntegrityReport]
    summary: dict[str, Any]
    combined_history_path: Optional[Path] = None


class AnalyzerPipeline:
    """High-level facade allowing either full-run or step-by-step (notebook cell) execution."""

    def __init__(
        self,
        config: AppConfig,
        *,
        kakao_client: Optional[KakaoPageClient] = None,
        comick_client: Optional[ComickClient] = None,
    ) -> None:
        self.config = config
        self.config.ensure_directories()
        self.db = AnalyzerDatabase(self.config.paths.resolve_database_path())
        self.checkpoint = CheckpointManager(self.db, self.config)
        self._kakao_client = kakao_client
        self._comick_client = comick_client

    async def __aenter__(self) -> "AnalyzerPipeline":
        await self.db.connect()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.db.close()

    async def discover_categories(self, *, use_cache_fallback: bool = False) -> list[Category]:
        """Fetch live KakaoPage categories and persist them to SQLite."""
        crawler = KakaoPageCrawler(self.config, self.db, client=self._kakao_client)
        try:
            return await crawler.discover_and_store_categories()
        except Exception:
            if use_cache_fallback:
                cached = await self.db.get_categories()
                if cached:
                    logger.warning("Falling back to cached categories from SQLite due to live fetch error.")
                    return cached
            raise

    async def run(
        self,
        *,
        all_categories: Optional[list[Category]] = None,
        include_category_ids: Optional[list[str]] = None,
        exclude_category_ids: Optional[list[str]] = None,
        select_all: bool = False,
        fresh: bool = False,
        skip_crawl: bool = False,
        skip_comick: bool = False,
        use_rich_live: bool = True,
        progress_callback: Optional[Callable[[ProgressMetrics], None]] = None,
    ) -> PipelineResult:
        """Execute full discovery -> crawl -> Comick comparison -> ranked export workflow."""
        if all_categories is None:
            all_categories = await self.discover_categories()

        selected_categories, excluded_ids = resolve_category_selection(
            all_categories,
            include_ids=include_category_ids,
            exclude_ids=exclude_category_ids,
            select_all=select_all,
        )
        if not selected_categories and not skip_crawl:
            raise ValueError("No categories remain after applying include and exclude selections.")

        selected_ids = [c.category_id for c in selected_categories]
        execution, output_dir, resumed = await self.checkpoint.start_or_resume_execution(
            selected_categories=selected_ids,
            excluded_categories=excluded_ids,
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

        category_integrity: list[CategoryIntegrityReport] = []
        comick_results: dict[str, ComickResult] = {}
        extra_integrity_notes: list[str] = []
        titles: list[KakaoTitle] = []
        status = "completed"
        notes: Optional[str] = None

        try:
            with progress:
                if not skip_crawl:
                    crawler = KakaoPageCrawler(
                        self.config,
                        self.db,
                        progress=progress,
                        client=self._kakao_client,
                    )
                    category_integrity = await crawler.crawl_selected_categories(
                        selected_categories,
                        all_categories=all_categories,
                        excluded_category_ids=excluded_ids,
                        execution_id=execution.execution_id,
                        resume=self.config.execution.resume and not fresh,
                        refresh_existing=self.config.execution.refresh_kakao_titles or True,
                    )

                titles = await self.db.get_titles_for_execution(
                    None if skip_crawl else execution.execution_id
                )
                if not titles and skip_crawl:
                    titles = await self.db.get_titles_for_execution(None)

                if not skip_comick and titles:
                    comparator = ComickComparator(
                        self.config,
                        self.db,
                        progress=progress,
                        client=self._comick_client,
                    )
                    comick_results = await comparator.compare_titles(
                        titles,
                        refresh=self.config.execution.refresh_comick,
                        compare_new_only=self.config.execution.compare_new_only,
                    )
                    if comparator.detail_enrichment_restricted:
                        extra_integrity_notes.append(
                            "Comick optional detail/chapter endpoints (/comic/{slug}, /chapters) returned HTTP 403 "
                            "(Cloudflare protection); title matching and latest chapter data used /v1.0/search directly "
                            "and scanlation groups were left blank."
                        )
                elif titles:
                    comick_results = await self.db.get_comick_results_map([t.kakao_id for t in titles])

                progress.metrics.set_phase("Exporting Ranked Reports")
                progress.refresh(force=True)

            summary = generate_full_execution_reports(
                output_dir,
                execution=execution,
                config=self.config,
                selected_categories=selected_categories,
                excluded_category_ids=excluded_ids,
                titles=titles,
                comick_map=comick_results,
                category_integrity=category_integrity,
                resumed=resumed,
                total_raw_discovered=progress.metrics.titles_discovered or len(titles),
                duplicates_removed=progress.metrics.duplicate_titles_removed,
                metrics_snapshot=progress.metrics.to_dict(),
                extra_integrity_notes=extra_integrity_notes,
            )

            combined_path: Optional[Path] = None
            if self.config.execution.export_combined_history:
                all_db_titles = await self.db.get_titles_for_execution(None)
                all_db_comick = await self.db.get_comick_results_map([t.kakao_id for t in all_db_titles])
                combined_path = export_combined_historical_dataset(
                    self.config.paths.resolve_outputs_dir(),
                    all_db_titles,
                    all_db_comick,
                    timestamp_tag=execution.execution_id,
                )

            if summary["integrity_report"]["warnings"]:
                status = "completed_with_warnings"
                notes = "; ".join(summary["integrity_report"]["warnings"][:5])

            await self.checkpoint.finalize_execution(
                execution.execution_id,
                total_titles=len(titles),
                status=status,
                notes=notes,
            )
            execution.status = status
            execution.total_titles = len(titles)
            execution.end_time = self.config.now().isoformat()

            return PipelineResult(
                execution=execution,
                output_dir=output_dir,
                resumed=resumed,
                selected_categories=selected_categories,
                excluded_category_ids=excluded_ids,
                titles=titles,
                comick_results=comick_results,
                category_integrity=category_integrity,
                summary=summary,
                combined_history_path=combined_path,
            )
        except KeyboardInterrupt:
            await self.checkpoint.finalize_execution(
                execution.execution_id,
                total_titles=len(titles),
                status="interrupted",
                notes="Interrupted by user; checkpoint saved for resume.",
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
