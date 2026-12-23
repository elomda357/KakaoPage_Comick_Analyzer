"""Resilient KakaoPage pagination engine with transient-empty detection, checkpointing, and cutoff recovery."""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Any, Optional

from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.database.models import Category, CategoryIntegrityReport, CrawlState, KakaoTitle
from src.kakao.client import KakaoPageClient
from src.kakao.parser import parse_genre_item

logger = get_logger("kakao.pagination")


@dataclass
class PageFetchOutcome:
    page: int
    items: list[dict[str, Any]]
    is_end: bool
    total_count: Optional[int]
    suspicious_empty: bool
    error: Optional[str] = None


def is_suspicious_empty_response(
    result: dict[str, Any],
    *,
    page: int,
    expected_pages: Optional[int],
) -> bool:
    """Distinguish KakaoPage's transient/cutoff empty payload from genuine end-of-pagination.

    Observed live signature of KakaoPage's backend cutoff / upstream timeout:
    - `list == []`
    - `is_end == True`
    - `total_count == 0` (explicitly present as 0 on page > 0!)
    - `display_ad` omitted from result
    while `page < expected_pages`.
    """
    items = result.get("list") or []
    if items:
        return False

    explicit_zero_total = result.get("total_count") == 0
    missing_ad = "display_ad" not in result

    if page == 0:
        # Page 0 returning empty for a category known to have titles is suspicious
        return bool(expected_pages and expected_pages > 0 and explicit_zero_total)

    if expected_pages is not None and page < expected_pages:
        if explicit_zero_total and missing_ad:
            return True
        if explicit_zero_total:
            return True
    return False


async def fetch_page_resilient(
    client: KakaoPageClient,
    *,
    category_uid: int,
    subcategory_uid: int,
    screen_uid: int,
    page: int,
    sort_type: str,
    is_complete: bool,
    expected_pages: Optional[int],
    empty_page_retries: int,
) -> PageFetchOutcome:
    """Fetch a single page, retrying suspicious transient empty responses before concluding cutoff."""
    last_result: dict[str, Any] = {}
    for attempt in range(empty_page_retries + 1):
        try:
            res = await client.get_genre_page(
                category_uid=category_uid,
                subcategory_uid=subcategory_uid,
                screen_uid=screen_uid,
                page=page,
                sort_type=sort_type,
                is_complete=is_complete,
            )
        except Exception as exc:
            return PageFetchOutcome(
                page=page,
                items=[],
                is_end=False,
                total_count=None,
                suspicious_empty=False,
                error=str(exc),
            )

        last_result = res
        items = res.get("list") or []
        is_end = bool(res.get("is_end"))
        total_count = res.get("total_count")
        suspicious = is_suspicious_empty_response(res, page=page, expected_pages=expected_pages)

        if not suspicious:
            return PageFetchOutcome(
                page=page,
                items=items,
                is_end=is_end,
                total_count=int(total_count) if isinstance(total_count, int) else None,
                suspicious_empty=False,
            )

        if attempt < empty_page_retries:
            delay = min(10.0, 1.0 * (2**attempt))
            logger.warning(
                f"Suspicious empty response (total_count=0) at cat={category_uid}:{subcategory_uid} "
                f"page={page} (expected_pages={expected_pages}); retry {attempt + 1}/{empty_page_retries} in {delay:.1f}s"
            )
            await asyncio.sleep(delay)

    return PageFetchOutcome(
        page=page,
        items=last_result.get("list") or [],
        is_end=bool(last_result.get("is_end")),
        total_count=int(last_result["total_count"]) if isinstance(last_result.get("total_count"), int) else None,
        suspicious_empty=True,
    )


async def crawl_category_pages(
    client: KakaoPageClient,
    db: AnalyzerDatabase,
    *,
    category: Category,
    execution_id: str,
    progress: Optional[ProgressDisplay] = None,
    resume: bool = True,
    refresh_existing: bool = True,
    sort_type: Optional[str] = None,
    is_complete: Optional[bool] = None,
    max_pages: Optional[int] = None,
    filter_subcategory_uids: Optional[set[int]] = None,
    exclude_subcategory_uids: Optional[set[int]] = None,
    checkpoint_category_id: Optional[str] = None,
    seen_kakao_ids: Optional[set[str]] = None,
) -> CategoryIntegrityReport:
    """Crawl all pages of a KakaoPage category with controlled concurrency and continuous checkpoints."""
    cfg = client.config
    effective_sort = sort_type or cfg.default_sort_type
    effective_complete = cfg.completed_only if is_complete is None else is_complete
    effective_max_pages = max_pages if max_pages is not None else cfg.max_pages_per_category
    state_key = checkpoint_category_id or category.category_id

    report = CategoryIntegrityReport(
        category_id=state_key,
        category_name=category.category_name,
        expected_total=category.total_count_estimate,
    )

    existing_state = await db.get_crawl_state(execution_id, state_key) if resume else None
    if existing_state and existing_state.status == "completed":
        logger.info(f"Skipping already completed category {category.display_label} (checkpoint resume)")
        report.expected_total = existing_state.expected_total_items
        report.pages_discovered = existing_state.total_pages_discovered or 0
        report.pages_processed = max(0, existing_state.last_completed_page + 1)
        report.unique_titles_collected = existing_state.items_collected
        report.status = "completed"
        if progress:
            progress.metrics.pages_discovered += report.pages_discovered
            progress.metrics.pages_processed += report.pages_processed
            progress.refresh()
        return report

    start_page = (existing_state.last_completed_page + 1) if (existing_state and existing_state.last_completed_page >= 0) else 0
    items_collected_total = existing_state.items_collected if existing_state else 0
    local_seen: set[str] = seen_kakao_ids if seen_kakao_ids is not None else set()

    # Step 1: Probe page 0 to determine authoritative total_count and expected page count
    p0 = await fetch_page_resilient(
        client,
        category_uid=category.category_uid,
        subcategory_uid=category.subcategory_uid,
        screen_uid=category.screen_uid,
        page=0,
        sort_type=effective_sort,
        is_complete=effective_complete,
        expected_pages=max(1, math.ceil((category.total_count_estimate or 24) / cfg.page_size)),
        empty_page_retries=cfg.empty_page_retries,
    )
    if p0.error:
        await db.upsert_crawl_state(
            CrawlState(
                category_id=state_key,
                execution_id=execution_id,
                current_page=0,
                last_completed_page=start_page - 1,
                status="failed",
                last_error=p0.error,
                items_collected=items_collected_total,
            )
        )
        report.failed_pages.append(0)
        report.status = "failed"
        report.warnings.append(f"Failed to fetch initial page 0: {p0.error}")
        return report

    expected_total = p0.total_count if p0.total_count is not None else category.total_count_estimate
    report.expected_total = expected_total
    page_size = max(1, len(p0.items) if len(p0.items) > 0 else cfg.page_size)
    expected_pages = math.ceil(expected_total / page_size) if expected_total and expected_total > 0 else (1 if p0.items else 0)
    if effective_max_pages is not None:
        planned_pages = min(expected_pages, effective_max_pages) if expected_pages > 0 else effective_max_pages
    else:
        planned_pages = expected_pages

    report.pages_discovered = planned_pages
    if progress:
        progress.metrics.pages_discovered += planned_pages
        if start_page > 0:
            progress.metrics.pages_processed += min(start_page, planned_pages)
        progress.refresh()

    await db.upsert_crawl_state(
        CrawlState(
            category_id=state_key,
            execution_id=execution_id,
            current_page=start_page,
            last_completed_page=start_page - 1,
            total_pages_discovered=planned_pages,
            expected_total_items=expected_total,
            items_collected=items_collected_total,
            status="running",
        )
    )

    async def _persist_outcome(outcome: PageFetchOutcome) -> None:
        nonlocal items_collected_total
        parsed_titles: list[KakaoTitle] = []
        for raw_item in outcome.items:
            t = parse_genre_item(raw_item, category=category, web_url=cfg.web_url)
            if t is None:
                continue
            if filter_subcategory_uids is not None and t.sub_category_uid not in filter_subcategory_uids:
                continue
            if exclude_subcategory_uids is not None and t.sub_category_uid in exclude_subcategory_uids:
                continue
            report.raw_items_seen += 1
            if t.kakao_id in local_seen:
                report.duplicates_skipped += 1
            else:
                local_seen.add(t.kakao_id)
                report.unique_titles_collected += 1
            parsed_titles.append(t)

        if parsed_titles:
            new_cnt, dup_cnt = await db.upsert_titles(
                parsed_titles,
                execution_id=execution_id,
                refresh_existing=refresh_existing,
            )
            items_collected_total += new_cnt
            if progress:
                progress.metrics.titles_discovered += len(parsed_titles)
                progress.metrics.unique_titles += new_cnt
                progress.metrics.duplicate_titles_removed += dup_cnt

        report.pages_processed += 1
        if progress:
            progress.metrics.pages_processed += 1
            progress.refresh()

    # Process page 0 if not already completed
    reached_end = False
    cutoff_detected = False
    current_page = start_page

    if start_page == 0:
        await _persist_outcome(p0)
        await db.upsert_crawl_state(
            CrawlState(
                category_id=state_key,
                execution_id=execution_id,
                current_page=1,
                last_completed_page=0,
                total_pages_discovered=planned_pages,
                expected_total_items=expected_total,
                items_collected=items_collected_total,
                status="running",
            )
        )
        current_page = 1
        if p0.is_end or not p0.items:
            reached_end = True
            if p0.suspicious_empty:
                cutoff_detected = True

    # Step 2: Controlled concurrent window pagination until confirmed end-of-pagination
    window_size = max(1, cfg.pagination_concurrency)
    consecutive_empty = 0

    while not reached_end:
        if effective_max_pages is not None and current_page >= effective_max_pages:
            logger.info(f"Reached configured max_pages={effective_max_pages} for {category.display_label}")
            break

        # Build next batch of page indices
        upper_bound = effective_max_pages if effective_max_pages is not None else (
            max(planned_pages + 2, current_page + window_size)
        )
        batch_pages = list(range(current_page, min(current_page + window_size, upper_bound)))
        if not batch_pages:
            break

        outcomes = await asyncio.gather(
            *(
                fetch_page_resilient(
                    client,
                    category_uid=category.category_uid,
                    subcategory_uid=category.subcategory_uid,
                    screen_uid=category.screen_uid,
                    page=p,
                    sort_type=effective_sort,
                    is_complete=effective_complete,
                    expected_pages=expected_pages,
                    empty_page_retries=cfg.empty_page_retries,
                )
                for p in batch_pages
            )
        )

        # Process outcomes strictly in ascending page order to preserve contiguous checkpointing
        last_good_page = current_page - 1
        for outcome in sorted(outcomes, key=lambda o: o.page):
            if outcome.error:
                report.failed_pages.append(outcome.page)
                logger.error(
                    f"Page {outcome.page} failed for {category.display_label}: {outcome.error}",
                    extra={"structured": {"category_id": state_key, "page": outcome.page, "error": outcome.error}},
                )
                continue

            if outcome.suspicious_empty:
                cutoff_detected = True
                reached_end = True
                report.server_cutoff_detected = True
                msg = (
                    f"KakaoPage server pagination cutoff detected at page {outcome.page} "
                    f"(expected ~{expected_pages} pages / {expected_total} items) for {category.category_name}."
                )
                report.warnings.append(msg)
                logger.warning(msg)
                break

            if outcome.items:
                consecutive_empty = 0
                await _persist_outcome(outcome)
                last_good_page = outcome.page
                if outcome.page >= report.pages_discovered:
                    extra_discovered = (outcome.page + 1) - report.pages_discovered
                    report.pages_discovered = outcome.page + 1
                    if progress:
                        progress.metrics.pages_discovered += extra_discovered
                if outcome.is_end:
                    reached_end = True
                    break
            else:
                consecutive_empty += 1
                if outcome.is_end or consecutive_empty >= 2:
                    reached_end = True
                    break

        current_page = batch_pages[-1] + 1
        await db.upsert_crawl_state(
            CrawlState(
                category_id=state_key,
                execution_id=execution_id,
                current_page=current_page,
                last_completed_page=max(last_good_page, existing_state.last_completed_page if existing_state else -1),
                total_pages_discovered=report.pages_discovered,
                expected_total_items=expected_total,
                items_collected=items_collected_total,
                status="running",
                last_error=(f"Failed pages: {report.failed_pages}" if report.failed_pages else None),
            )
        )

    final_status = "completed"
    if report.failed_pages:
        final_status = "partial_cutoff" if cutoff_detected else "completed_with_errors"
    elif cutoff_detected:
        final_status = "partial_cutoff"

    report.status = final_status
    await db.upsert_crawl_state(
        CrawlState(
            category_id=state_key,
            execution_id=execution_id,
            current_page=current_page,
            last_completed_page=max(current_page - 1, 0),
            total_pages_discovered=report.pages_discovered,
            expected_total_items=expected_total,
            items_collected=items_collected_total,
            status=final_status,
            last_error="; ".join(report.warnings) if report.warnings else None,
        )
    )
    return report
