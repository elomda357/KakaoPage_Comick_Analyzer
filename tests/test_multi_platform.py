"""Unit tests for multi-platform registry, connectors, cross-platform deduplication, Comick cache, and metric-safe reports."""

import csv
import json

import httpx
import pytest

from src.comick.client import ComickClient
from src.comick.search import ComickComparator
from src.core.config import AppConfig
from src.database.database import AnalyzerDatabase
from src.database.models import (
    METRIC_KAKAO_VIEWS,
    METRIC_MRBLUE_VIEWS,
    METRIC_NAVER_FAVORITE_COUNT,
    METRIC_NAVER_POPULARITY_RANK,
    METRIC_NAVER_SERIES_SALES_RANK,
    METRIC_RIDI_REVIEW_COUNT,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformTitle,
)
from src.export.multi_export import rank_within_each_platform
from src.matching.deduplicator import CrossPlatformDeduplicator
from src.multi_pipeline import MultiPlatformPipeline
from src.platforms import PlatformConnector, PlatformRegistry, get_default_registry
from src.platforms.base import PlatformCrawlOutcome, resolve_platform_category_selection
from src.platforms.mrblue.connector import MrBlueConnector
from src.platforms.naver_series.connector import NaverSeriesConnector
from src.platforms.naver_webtoon.connector import NaverWebtoonConnector
from src.platforms.ridi.connector import RidiConnector


def test_registry_extensibility_without_rewriting_core():
    reg = get_default_registry()
    assert set(reg.list_platform_ids()) == {
        "kakao_page",
        "naver_webtoon",
        "naver_series",
        "kakao_webtoon",
        "mrblue",
        "ridi",
    }

    class DummyFuturePlatform(PlatformConnector):
        platform_id = "lezhin"
        display_name = "Lezhin"
        report_filename = "lezhin_titles.csv"

        async def check_availability(self):
            return self.base_availability()

        async def discover_categories(self):
            return [], self.base_availability()

        async def crawl_categories(self, selected_categories, **kwargs):
            return PlatformCrawlOutcome(platform=self.platform_id, availability=self.base_availability())

    reg.register(DummyFuturePlatform)
    assert "lezhin" in reg.list_platform_ids()
    assert reg.report_filename_for("lezhin") == "lezhin_titles.csv"


def test_platform_category_selection_include_exclude_and_root_expansion():
    cats = [
        PlatformCategory("naver_webtoon", "all_genres", "전체", "All", None, 500, is_root=True),
        PlatformCategory("naver_webtoon", "genre:ACTION", "액션", "Action", "all_genres", 200),
        PlatformCategory("naver_webtoon", "genre:FANTASY", "판타지", "Fantasy", "all_genres", 200),
        PlatformCategory("naver_webtoon", "genre:PURE", "로맨스", "Romance", "all_genres", 100),
    ]
    res, exc = resolve_platform_category_selection(
        cats,
        include_ids=["naver_webtoon::all_genres"],
        exclude_ids=["genre:PURE"],
    )
    assert [c.category_id for c in res] == ["genre:ACTION", "genre:FANTASY"]
    assert exc == ["genre:PURE"]


def test_mrblue_and_naver_series_html_parsers():
    mrblue_html = """
    <ul>
      <a href="/webtoon/genre/action">액션</a>
      <a href="/webtoon/genre/bl">BL</a>
      <li data-pid="wt_000078276">
        <span class="tit"><a href="/webtoon/wt_000078276" title="혈우 [스크롤]">혈우 [스크롤]</a></span>
        <a href="/author?id=1">황성</a>
        <span class="view">640.4만</span>
        <span>완결</span>
      </li>
    </ul>
    """
    genres = MrBlueConnector.parse_webtoon_genres(mrblue_html)
    assert genres == [("action", "액션"), ("bl", "BL")]
    cat = PlatformCategory("mrblue", "webtoon:action", "미스터블루 웹툰 - 액션", "MrBlue Webtoon - Action")
    cards = MrBlueConnector.parse_work_cards(mrblue_html, category=cat)
    assert len(cards) == 1
    assert cards[0].korean_title == "혈우 [스크롤]"
    assert cards[0].popularity_metric_type == METRIC_MRBLUE_VIEWS
    assert cards[0].popularity_numeric == 6_404_000.0
    assert cards[0].is_completed is True

    series_html = """
    <div>총 <em>3,687</em>작품</div>
    <a href="/comic/categoryProductList.series?categoryTypeCode=genre&genreCode=88">무협</a>
    <ul class="lst_thum v1">
      <li>
        <a href="/comic/detail.series?productNo=1940031" title="고수"><strong>고수</strong></a>
        <p class="writer"><span class="author">류기운</span><span class="author">문정후</span></p>
        <em class="score_num">9.8</em>
      </li>
    </ul>
    <div class="pagenate"><strong>1</strong><a href="?page=2">2</a></div>
    """
    assert NaverSeriesConnector.parse_genre_links(series_html, "comic") == [("88", "무협")]
    assert NaverSeriesConnector.parse_total_count(series_html) == 3687
    s_cat = PlatformCategory("naver_series", "comic:88", "네이버 시리즈 만화 - 무협", "Naver Series Comics - Martial Arts")
    s_cards, has_next = NaverSeriesConnector.parse_listing_cards(series_html, section="comic", category=s_cat, rank_start=0)
    assert has_next is True
    assert len(s_cards) == 1
    assert s_cards[0].korean_title == "고수"
    assert s_cards[0].popularity_metric_type == METRIC_NAVER_SERIES_SALES_RANK
    assert s_cards[0].popularity_numeric == 1.0
    assert s_cards[0].platform_metadata["star_score"] == 9.8


async def test_ridi_cloudflare_403_reported_honestly_and_parser_never_labels_views(tmp_path):
    def cf_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="<html><head><title>Just a moment...</title></head></html>")

    cfg = AppConfig()
    async with AnalyzerDatabase(tmp_path / "ridi.db") as db:
        conn = RidiConnector(cfg, db, transport=httpx.MockTransport(cf_handler))
        cats, avail = await conn.discover_categories()
        assert cats == []
        assert avail.accessible is False
        assert avail.status == "unavailable"
        assert any("Cloudflare" in e for e in avail.errors)

    # Verify RIDI book parser strictly uses ridi_review_count (never views!)
    rcat = PlatformCategory("ridi", "1600", "리디 웹툰", "RIDI Webtoon")
    pt = RidiConnector.parse_book_item(
        {"book_id": "12345", "title": "리디 인기작", "authors": [{"name": "홍길동"}], "rating": {"buyer_rating_count": 4200, "buyer_rating_score": 4.9}},
        category=rcat,
        rank_position=1,
    )
    assert pt is not None
    assert pt.popularity_metric_type == METRIC_RIDI_REVIEW_COUNT
    assert pt.popularity_numeric == 4200.0
    assert "views" not in pt.popularity_metric_type


def test_cross_platform_deduplication_preserves_all_sources_and_flags_uncertain():
    t_kakao = PlatformTitle("kakao_page", "69106589", "혈우", "https://page.kakao.com/content/69106589", "10:112", authors="황성", popularity_raw="2213780", popularity_numeric=2213780.0, popularity_metric_type=METRIC_KAKAO_VIEWS)
    t_mrblue = PlatformTitle("mrblue", "wt_000078276", "혈우 [스크롤]", "https://www.mrblue.com/webtoon/wt_000078276", "webtoon:action", authors="황성", popularity_raw="3.6만", popularity_numeric=36000.0, popularity_metric_type=METRIC_MRBLUE_VIEWS)
    t_naver = PlatformTitle("naver_webtoon", "832677", "절대군림", "https://comic.naver.com/webtoon/list?titleId=832677", "genre:HISTORICAL", authors="박시대 / 장영훈", popularity_raw="416659", popularity_numeric=416659.0, popularity_metric_type=METRIC_NAVER_FAVORITE_COUNT)
    t_fuzzy = PlatformTitle("naver_series", "999999", "절대군림 외전편", "https://series.naver.com/comic/detail.series?productNo=999999", "comic:88", authors="다른작가", popularity_raw="5", popularity_numeric=5.0, popularity_metric_type=METRIC_NAVER_SERIES_SALES_RANK)

    deduper = CrossPlatformDeduplicator()
    out = deduper.deduplicate([t_kakao, t_mrblue, t_naver, t_fuzzy])

    # Every source record is preserved!
    assert len(out.titles) == 4
    # KakaoPage 혈우 and MrBlue 혈우 [스크롤] share the same unified work_id!
    assert t_kakao.work_id == t_mrblue.work_id
    assert len(out.confirmed_matches) == 1
    assert out.confirmed_matches[0].match_status == "Confirmed"
    # Fuzzy match with different author is isolated in uncertain_matches, NOT falsely merged!
    assert t_naver.work_id != t_fuzzy.work_id
    assert len(out.uncertain_matches) == 1
    assert out.uncertain_matches[0].match_status == "Uncertain"


def test_platform_aware_ranking_respects_metric_direction():
    # Rank-based platform (Naver Series sales rank): #1 must rank ABOVE #25!
    s1 = PlatformTitle("naver_series", "a", "Rank25", "u1", "c", popularity_raw="25", popularity_numeric=25.0, popularity_metric_type=METRIC_NAVER_SERIES_SALES_RANK)
    s2 = PlatformTitle("naver_series", "b", "Rank1", "u2", "c", popularity_raw="1", popularity_numeric=1.0, popularity_metric_type=METRIC_NAVER_SERIES_SALES_RANK)
    s3 = PlatformTitle("naver_series", "c", "Missing", "u3", "c")

    # Count-based platform (KakaoPage views): 5M must rank ABOVE 100k!
    k1 = PlatformTitle("kakao_page", "1", "Low", "u4", "c", popularity_raw="100000", popularity_numeric=100_000.0, popularity_metric_type=METRIC_KAKAO_VIEWS)
    k2 = PlatformTitle("kakao_page", "2", "High", "u5", "c", popularity_raw="5000000", popularity_numeric=5_000_000.0, popularity_metric_type=METRIC_KAKAO_VIEWS)

    ranked = rank_within_each_platform([s1, s2, s3, k1, k2])
    assert [t.korean_title for t in ranked["naver_series"]] == ["Rank1", "Rank25", "Missing"]
    assert ranked["naver_series"][0].platform_rank == 1
    assert ranked["naver_series"][2].platform_percentile is None
    assert [t.korean_title for t in ranked["kakao_page"]] == ["High", "Low"]
    assert ranked["kakao_page"][0].platform_rank == 1


async def test_fault_isolation_and_deduplicated_comick_search_and_enabled_only_exports(tmp_path):
    """Verify:
    1. A failing/unavailable platform (RIDI) does NOT stop other enabled platforms (Naver Webtoon + MrBlue).
    2. A shared title ('혈우') across two platforms queries Comick.dev ONLY ONCE!
    3. Only CSVs for enabled platforms are generated (no kakao_titles.csv when kakao_page not enabled!).
    """
    comick_calls = {"search": 0}

    def naver_handler(req: httpx.Request) -> httpx.Response:
        if "/api/webtoon/titlelist/genre" in req.url.path:
            if req.url.params.get("genre") == "ACTION":
                return httpx.Response(
                    200,
                    json={
                        "titleList": [{"titleId": 100, "titleName": "혈우", "author": "황성", "starScore": 9.9, "finish": False, "adult": False}],
                        "pageInfo": {"totalRows": 1, "totalPages": 1},
                    },
                )
            return httpx.Response(404, json={})
        if "/api/webtoon/titlelist/weekday" in req.url.path:
            return httpx.Response(200, json={"titleListMap": {}})
        if "/api/webtoon/titlelist/finished" in req.url.path:
            return httpx.Response(200, json={"titleList": [], "pageInfo": {"totalRows": 0, "totalPages": 0}})
        if "/api/article/list/info" in req.url.path:
            return httpx.Response(200, json={"favoriteCount": 55000, "finished": False, "curationTagList": []})
        return httpx.Response(404)

    def mrblue_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/webtoon/genre/all":
            return httpx.Response(200, text='<a href="/webtoon/genre/action">액션</a>')
        if req.url.path == "/comic/list":
            return httpx.Response(200, text="")
        if req.url.path == "/webtoon/genre/action/1":
            return httpx.Response(
                200,
                text='<li data-pid="wt_1"><span class="tit"><a href="/webtoon/wt_1" title="혈우 [스크롤]">혈우 [스크롤]</a></span><a href="/author?id=1">황성</a><span class="view">3.6만</span></li>',
            )
        return httpx.Response(200, text="")

    def ridi_cf_handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="<html><title>Just a moment...</title></html>")

    def comick_handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/v1.0/search":
            comick_calls["search"] += 1
            return httpx.Response(200, json=[])
        return httpx.Response(404)

    cfg = AppConfig()
    cfg.paths.base_dir = str(tmp_path)
    cfg.comick.requests_per_second = 200.0
    cfg.comick.burst_size = 50
    for p in cfg.platforms.values():
        p.requests_per_second = 200.0
        p.burst_size = 50

    async with AnalyzerDatabase(cfg.paths.resolve_database_path()) as _init_db:
        pass

    async with ComickClient(cfg.comick, transport=httpx.MockTransport(comick_handler)) as c_client:
        async with MultiPlatformPipeline(cfg, comick_client=c_client) as mp:
            mp._connector_overrides = {
                "naver_webtoon": NaverWebtoonConnector(cfg, mp.db, transport=httpx.MockTransport(naver_handler)),
                "mrblue": MrBlueConnector(cfg, mp.db, transport=httpx.MockTransport(mrblue_handler)),
                "ridi": RidiConnector(cfg, mp.db, transport=httpx.MockTransport(ridi_cf_handler)),
            }
            result = await mp.run(
                enabled_platforms=["naver_webtoon", "mrblue", "ridi"],
                select_all_platforms=True,
                fresh=True,
                use_rich_live=False,
            )

    # Fault isolation: RIDI failed with Cloudflare 403, Naver Webtoon & MrBlue both succeeded!
    assert result.availability_reports["ridi"].status == "unavailable"
    assert result.availability_reports["naver_webtoon"].status == "ok"
    assert result.availability_reports["mrblue"].status == "ok"
    assert len(result.titles) == 2

    # Deduplication + Comick search deduplication: '혈우' + '혈우 [스크롤]' searched ONLY ONCE on Comick!
    assert len(result.cross_platform_matches) == 1
    assert result.cross_platform_matches[0].match_status == "Confirmed"
    assert comick_calls["search"] == 1

    # Verify enabled-only platform CSV rule!
    assert (result.output_dir / "all_platform_titles.csv").exists()
    assert (result.output_dir / "naver_webtoon_titles.csv").exists()
    assert (result.output_dir / "mrblue_titles.csv").exists()
    assert (result.output_dir / "ridi_titles.csv").exists()
    assert (result.output_dir / "cross_platform_duplicates.csv").exists()
    assert (result.output_dir / "platform_availability_report.json").exists()
    # Disabled platforms MUST NOT have CSVs exported!
    assert not (result.output_dir / "kakao_titles.csv").exists()
    assert not (result.output_dir / "naver_series_titles.csv").exists()
    assert not (result.output_dir / "kakao_webtoon_titles.csv").exists()

    # Verify distinct metric types preserved in all_platform_titles.csv
    with (result.output_dir / "all_platform_titles.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    metrics_by_plat = {r["Platform"]: r["Popularity Metric Type"] for r in rows}
    assert metrics_by_plat["naver_webtoon"] == METRIC_NAVER_FAVORITE_COUNT
    assert metrics_by_plat["mrblue"] == METRIC_MRBLUE_VIEWS
