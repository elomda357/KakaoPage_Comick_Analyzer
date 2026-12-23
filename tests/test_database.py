"""Unit tests for async SQLite database persistence, deduplication, multi-category links, and checkpoints."""

import asyncio

from src.database.database import AnalyzerDatabase
from src.database.models import Category, ComickResult, CrawlState, ExecutionRecord, KakaoTitle


async def test_database_multi_category_deduplication_and_sorting(tmp_path):
    async with AnalyzerDatabase(tmp_path / "state.db") as db:
        await db.upsert_categories(
            [
                Category("10:115", 10, 115, 82, "웹툰 - 판타지", "Comic - Fantasy", "10:0", 100, False),
                Category("10:122", 10, 122, 82, "웹툰 - 액션", "Comic - Action", "10:0", 80, False),
            ]
        )
        cats = await db.get_categories()
        assert len(cats) == 2

        t1_cat_a = KakaoTitle("1001", "인기작", "https://page.kakao.com/content/1001", "10:115", "웹툰 - 판타지", "Comic - Fantasy", 10, 115, view_count_raw="500000", view_count=500_000)
        t1_cat_b = KakaoTitle("1001", "인기작", "https://page.kakao.com/content/1001", "10:122", "웹툰 - 액션", "Comic - Action", 10, 122, view_count_raw="500000", view_count=500_000)
        t2_no_views = KakaoTitle("1002", "조회수없음", "https://page.kakao.com/content/1002", "10:115", "웹툰 - 판타지", "Comic - Fantasy", 10, 115, view_count_raw=None, view_count=None)
        t3_top = KakaoTitle("1003", "최고인기작", "https://page.kakao.com/content/1003", "10:122", "웹툰 - 액션", "Comic - Action", 10, 122, view_count_raw="2000000", view_count=2_000_000)

        new1, dup1 = await db.upsert_titles([t1_cat_a, t2_no_views], execution_id="run1")
        new2, dup2 = await db.upsert_titles([t1_cat_b, t3_top], execution_id="run1")
        assert (new1, dup1) == (2, 0)
        assert (new2, dup2) == (1, 1)

        titles = await db.get_titles_for_execution("run1")
        # Sorted DESC with missing view count strictly last!
        assert [t.kakao_id for t in titles] == ["1003", "1001", "1002"]
        # Duplicate title 1001 preserved BOTH category associations!
        assert set(titles[1].category_ids) == {"10:115", "10:122"}


async def test_database_concurrent_writes_and_execution_resume(tmp_path):
    async with AnalyzerDatabase(tmp_path / "concurrent.db") as db:
        rec = ExecutionRecord(
            execution_id="2026-12-23_010000",
            start_time="2026-12-23T01:00:00+02:00",
            selected_categories=["10:122", "10:115"],
            excluded_categories=["10:119"],
            status="interrupted",
            output_dir=str(tmp_path / "out"),
        )
        await db.create_execution(rec)

        found = await db.get_latest_incomplete_execution(["10:115", "10:122"], ["10:119"])
        assert found is not None
        assert found.execution_id == "2026-12-23_010000"

        # Stress concurrent async writes (verifies lock prevents SQLITE_BUSY)
        async def _writer(i: int) -> None:
            await db.upsert_crawl_state(
                CrawlState(
                    category_id=f"10:{i}",
                    execution_id="2026-12-23_010000",
                    current_page=i,
                    last_completed_page=i - 1,
                    status="running",
                )
            )
            await db.upsert_comick_results(
                [
                    ComickResult(
                        kakao_id=str(5000 + i),
                        match_status="Not found on Comick",
                        comick_status_bucket="Not Found",
                    )
                ]
            )

        await asyncio.gather(*(_writer(i) for i in range(25)))
        cmap = await db.get_comick_results_map()
        assert len(cmap) == 25
