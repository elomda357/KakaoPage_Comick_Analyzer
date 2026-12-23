"""Unit tests for resilient KakaoPage pagination, transient empty retry, cutoff fallback, and resume."""

import httpx
import pytest

from src.core.config import AppConfig, KakaoConfig
from src.database.database import AnalyzerDatabase
from src.database.models import Category, CrawlState
from src.kakao.client import KakaoPageClient
from src.kakao.crawler import KakaoPageCrawler
from src.kakao.pagination import crawl_category_pages


def _make_item(series_id: int, sub_uid: int = 122, views: int | None = 10000) -> dict:
    return {
        "series_id": series_id,
        "category_uid": 10,
        "category": "웹툰",
        "sub_category_uid": sub_uid,
        "sub_category": "액션" if sub_uid == 122 else "로맨스",
        "title": f"테스트 웹툰 {series_id}",
        "authors": "작가",
        "on_issue": "Y",
        "service_property": {"view_count": views} if views is not None else {},
        "translate_property": {
            "category": {"en": "Comic"},
            "sub_category": {"en": "Action" if sub_uid == 122 else "Romance"},
        },
    }


async def test_pagination_retries_transient_empty_and_deduplicates(tmp_path):
    """Verify page 1 returning transient total_count=0 is retried rather than stopping prematurely."""
    p1_attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        p = int(request.url.params.get("page", "0"))
        if p == 0:
            return httpx.Response(
                200,
                json={
                    "result_code": 0,
                    "result": {
                        "total_count": 5,
                        "is_end": False,
                        "display_ad": {},
                        "list": [_make_item(1, views=50000), _make_item(2, views=None)],
                    },
                },
            )
        if p == 1:
            p1_attempts["count"] += 1
            if p1_attempts["count"] == 1:
                # Simulate KakaoPage transient empty cutoff response!
                return httpx.Response(
                    200,
                    json={"result_code": 0, "result": {"total_count": 0, "is_end": True, "list": []}},
                )
            return httpx.Response(
                200,
                json={
                    "result_code": 0,
                    "result": {
                        "is_end": False,
                        "display_ad": {},
                        # Includes duplicate series_id=2 to test deduplication
                        "list": [_make_item(2, views=20000), _make_item(3, views=30000)],
                    },
                },
            )
        if p == 2:
            return httpx.Response(
                200,
                json={
                    "result_code": 0,
                    "result": {
                        "is_end": True,
                        "display_ad": {},
                        "list": [_make_item(4, views=40000)],
                    },
                },
            )
        return httpx.Response(200, json={"result_code": 0, "result": {"is_end": True, "display_ad": {}, "list": []}})

    cfg = KakaoConfig(
        page_size=2,
        pagination_concurrency=1,
        requests_per_second=200.0,
        burst_size=50,
        empty_page_retries=2,
    )
    cat = Category("10:122", 10, 122, 82, "웹툰 - 액션", "Comic - Action", "10:0", 5, False)

    async with AnalyzerDatabase(tmp_path / "test.db") as db:
        async with KakaoPageClient(cfg, transport=httpx.MockTransport(handler)) as client:
            rep = await crawl_category_pages(client, db, category=cat, execution_id="exec_1")
        titles = await db.get_titles_for_execution("exec_1")

    assert p1_attempts["count"] == 2  # Retried once and succeeded!
    assert rep.status == "completed"
    assert not rep.server_cutoff_detected
    assert rep.duplicates_skipped == 1
    assert len(titles) == 4
    # Sorted descending by views
    assert [t.kakao_id for t in titles] == ["1", "4", "3", "2"]


async def test_pagination_resumes_from_checkpoint(tmp_path):
    """Verify interrupted crawl resumes from last_completed_page + 1 without re-fetching page 0."""
    pages_requested: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = int(request.url.params.get("page", "0"))
        pages_requested.append(p)
        if p == 0:
            return httpx.Response(
                200,
                json={"result_code": 0, "result": {"total_count": 4, "is_end": False, "display_ad": {}, "list": [_make_item(10), _make_item(11)]}},
            )
        if p == 1:
            return httpx.Response(
                200,
                json={"result_code": 0, "result": {"is_end": True, "display_ad": {}, "list": [_make_item(12), _make_item(13)]}},
            )
        return httpx.Response(200, json={"result_code": 0, "result": {"is_end": True, "display_ad": {}, "list": []}})

    cfg = KakaoConfig(page_size=2, pagination_concurrency=1, requests_per_second=200.0, burst_size=50)
    cat = Category("10:122", 10, 122, 82, "웹툰 - 액션", "Comic - Action", "10:0", 4, False)

    async with AnalyzerDatabase(tmp_path / "resume.db") as db:
        # Simulate checkpoint after completing page 0
        await db.upsert_crawl_state(
            CrawlState(
                category_id="10:122",
                execution_id="exec_resume",
                current_page=1,
                last_completed_page=0,
                total_pages_discovered=2,
                expected_total_items=4,
                items_collected=2,
                status="running",
            )
        )
        async with KakaoPageClient(cfg, transport=httpx.MockTransport(handler)) as client:
            rep = await crawl_category_pages(client, db, category=cat, execution_id="exec_resume", resume=True)
        titles = await db.get_titles_for_execution("exec_resume")

    assert rep.status == "completed"
    # Page 0 is probed for metadata only, page 1 is fetched and persisted (only IDs 12 & 13 added)
    assert 1 in pages_requested
    assert {t.kakao_id for t in titles} == {"12", "13"}


async def test_uncapped_webtoon_all_fallback_on_persistent_cutoff(tmp_path):
    """When a Webtoon subcategory hits persistent total_count=0 cutoff, fallback to uncapped 10:0 recovers missing items."""

    def handler(request: httpx.Request) -> httpx.Response:
        sub = int(request.url.params.get("subcategory_uid", "0"))
        p = int(request.url.params.get("page", "0"))
        if sub == 121:  # Romance hits cutoff at page 1
            if p == 0:
                return httpx.Response(
                    200,
                    json={"result_code": 0, "result": {"total_count": 4, "is_end": False, "display_ad": {}, "list": [_make_item(101, 121, 9000), _make_item(102, 121, 8000)]}},
                )
            return httpx.Response(
                200,
                json={"result_code": 0, "result": {"total_count": 0, "is_end": True, "list": []}},
            )
        if sub == 0:  # Uncapped Webtoon ALL has all items across genres
            if p == 0:
                return httpx.Response(
                    200,
                    json={
                        "result_code": 0,
                        "result": {
                            "total_count": 5,
                            "is_end": False,
                            "display_ad": {},
                            "list": [_make_item(101, 121, 9000), _make_item(999, 122, 99999)],  # 999 is Action, must be filtered out!
                        },
                    },
                )
            return httpx.Response(
                200,
                json={
                    "result_code": 0,
                    "result": {
                        "is_end": True,
                        "display_ad": {},
                        "list": [_make_item(103, 121, 70000), _make_item(104, 121, 60000)],
                    },
                },
            )
        return httpx.Response(200, json={"result_code": 0, "result": {"is_end": True, "list": []}})

    app_cfg = AppConfig()
    app_cfg.kakao.page_size = 2
    app_cfg.kakao.pagination_concurrency = 1
    app_cfg.kakao.requests_per_second = 200.0
    app_cfg.kakao.burst_size = 50
    app_cfg.kakao.empty_page_retries = 1
    app_cfg.kakao.fetch_details_for_missing_views = False

    root_wt = Category("10:0", 10, 0, 82, "웹툰 - 전체", "Comic - All", None, 5, True)
    rom_cat = Category("10:121", 10, 121, 82, "웹툰 - 로맨스", "Comic - Romance", "10:0", 4, False)

    async with AnalyzerDatabase(tmp_path / "fallback.db") as db:
        async with KakaoPageClient(app_cfg.kakao, transport=httpx.MockTransport(handler)) as client:
            crawler = KakaoPageCrawler(app_cfg, db, client=client)
            reports = await crawler.crawl_selected_categories(
                [rom_cat],
                all_categories=[root_wt, rom_cat],
                excluded_category_ids=[],
                execution_id="exec_fb",
            )
        titles = await db.get_titles_for_execution("exec_fb")

    assert reports[0].used_uncapped_fallback is True
    assert reports[0].status == "completed"
    # Should have all 4 Romance titles and MUST NOT contain Action title 999!
    assert {t.kakao_id for t in titles} == {"101", "102", "103", "104"}
