"""Live integration tests against real KakaoPage and Comick.dev endpoints."""

import pytest

from src.comick.search import ComickComparator
from src.core.config import AppConfig
from src.database.database import AnalyzerDatabase
from src.database.models import KakaoTitle
from src.kakao.categories import discover_categories
from src.kakao.client import KakaoPageClient
from src.pipeline import AnalyzerPipeline

pytestmark = pytest.mark.live


async def test_live_kakao_dynamic_category_discovery():
    cfg = AppConfig()
    async with KakaoPageClient(cfg.kakao) as client:
        cats = await discover_categories(client, concurrency=3)

    assert len(cats) >= 15
    ids = {c.category_id for c in cats}
    # Webtoon root + Action + Martial Arts should exist dynamically
    assert "10:0" in ids
    assert "10:122" in ids
    assert "10:112" in ids
    for c in cats:
        assert c.category_name
        assert c.total_count_estimate is None or c.total_count_estimate >= 0


async def test_live_comick_known_matches_and_missing_title(tmp_path):
    """Test real KakaoPage titles known to exist on Comick plus a guaranteed missing title."""
    cfg = AppConfig()
    cfg.paths.base_dir = str(tmp_path)
    cfg.comick.requests_per_second = 3.0
    cfg.comick.search_concurrency = 2

    test_titles = [
        # Known mega-hit with KakaoPage URL linked on Comick
        KakaoTitle(
            kakao_id="50866481",
            korean_title="나 혼자만 레벨업",
            kakao_url="https://page.kakao.com/content/50866481",
            category_id="10:115",
            category_name="웹툰 - 판타지",
            category_name_en="Comic - Fantasy",
            root_category_uid=10,
            sub_category_uid=115,
            view_count_raw="797075299",
            view_count=797_075_299,
        ),
        # Known hit with KakaoPage URL linked on Comick
        KakaoTitle(
            kakao_id="58095657",
            korean_title="회귀자 사용설명서",
            kakao_url="https://page.kakao.com/content/58095657",
            category_id="10:115",
            category_name="웹툰 - 판타지",
            category_name_en="Comic - Fantasy",
            root_category_uid=10,
            sub_category_uid=115,
            view_count_raw="47020805",
            view_count=47_020_805,
        ),
        # Known title with KakaoPage edition bracket suffix [19세 완전판]
        KakaoTitle(
            kakao_id="70833316",
            korean_title="아이는 갖고 싶어 [19세 완전판]",
            kakao_url="https://page.kakao.com/content/70833316",
            category_id="10:121",
            category_name="웹툰 - 로맨스",
            category_name_en="Comic - Romance",
            root_category_uid=10,
            sub_category_uid=121,
            view_count_raw="121435",
            view_count=121_435,
        ),
        # Guaranteed non-existent title
        KakaoTitle(
            kakao_id="999999999",
            korean_title="존재하지않는테스트작품_ZXQ998877",
            kakao_url="https://page.kakao.com/content/999999999",
            category_id="10:122",
            category_name="웹툰 - 액션",
            category_name_en="Comic - Action",
            root_category_uid=10,
            sub_category_uid=122,
            view_count_raw="100",
            view_count=100,
        ),
    ]

    async with AnalyzerDatabase(tmp_path / "live.db") as db:
        comp = ComickComparator(cfg, db)
        results = await comp.compare_titles(test_titles, refresh=True)

    solo = results["50866481"]
    assert solo.comick_status_bucket == "Found"
    assert solo.match_score == 100.0
    assert solo.comick_url and "solo-leveling" in solo.comick_url
    assert solo.latest_chapter is not None
    if not comp.detail_enrichment_restricted:
        assert solo.kakao_id_verified is True
        assert len(solo.scanlation_groups) > 0

    reg = results["58095657"]
    assert reg.comick_status_bucket == "Found"
    assert reg.match_score == 100.0
    assert reg.latest_chapter is not None

    baby = results["70833316"]
    assert baby.comick_status_bucket == "Found"
    assert baby.match_score >= 95.0

    missing = results["999999999"]
    assert missing.comick_status_bucket == "Not Found"
    assert missing.match_status == "Not found on Comick"


async def test_live_end_to_end_bounded_pipeline(tmp_path):
    """Run full live end-to-end pipeline on 1 real page (24 real Webtoon Action titles) and verify all exports."""
    cfg = AppConfig()
    cfg.paths.base_dir = str(tmp_path)
    cfg.kakao.max_pages_per_category = 1
    cfg.kakao.pagination_concurrency = 2
    cfg.comick.search_concurrency = 4
    cfg.comick.requests_per_second = 3.0

    async with AnalyzerPipeline(cfg) as pipeline:
        result = await pipeline.run(
            include_category_ids=["10:122"],
            exclude_category_ids=["10:119"],
            fresh=True,
            use_rich_live=False,
        )

    assert len(result.titles) > 0
    assert result.summary["validation"]["valid"] is True
    assert (result.output_dir / "complete_ranked_results.csv").exists()
    assert (result.output_dir / "not_found_on_comick.csv").exists()
    assert (result.output_dir / "comick_found.csv").exists()
    assert (result.output_dir / "uncertain_matches.csv").exists()
    assert (result.output_dir / "kakao_discovered.csv").exists()
    assert (result.output_dir / "summary.json").exists()
    assert (result.output_dir / "logs.txt").exists()

    # Verify descending popularity ordering among non-null view counts
    views = [t.view_count for t in result.titles if t.view_count is not None]
    assert views == sorted(views, reverse=True)
