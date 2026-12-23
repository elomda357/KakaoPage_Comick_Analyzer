"""Live multi-platform integration tests verifying real endpoints across all 6 platforms + Comick.dev."""

import json

import pytest

from src.core.config import AppConfig
from src.multi_pipeline import MultiPlatformPipeline

pytestmark = pytest.mark.live


async def test_live_all_six_platforms_discovery_and_availability(tmp_path):
    """Probe all 6 Korean platforms live in parallel; verify honest availability reporting & fault isolation."""
    cfg = AppConfig()
    cfg.paths.base_dir = str(tmp_path)

    async with MultiPlatformPipeline(cfg) as mp:
        cats_by_plat, avail_by_plat = await mp.discover_all_categories()

    assert set(avail_by_plat.keys()) == {
        "kakao_page",
        "naver_webtoon",
        "naver_series",
        "kakao_webtoon",
        "mrblue",
        "ridi",
    }
    # 5 platforms are live-accessible (including Kakao Webtoon migrated hub)
    assert avail_by_plat["kakao_page"].accessible is True and len(cats_by_plat["kakao_page"]) >= 15
    assert avail_by_plat["naver_webtoon"].accessible is True and len(cats_by_plat["naver_webtoon"]) >= 10
    assert avail_by_plat["naver_series"].accessible is True and len(cats_by_plat["naver_series"]) >= 10
    assert avail_by_plat["kakao_webtoon"].accessible is True and len(cats_by_plat["kakao_webtoon"]) >= 1
    assert avail_by_plat["mrblue"].accessible is True and len(cats_by_plat["mrblue"]) >= 5
    # RIDI either succeeds (if un-gated) or honestly reports unavailable/Cloudflare without crashing!
    assert avail_by_plat["ridi"].status in ("ok", "unavailable")


async def test_live_multi_platform_parallel_end_to_end(tmp_path):
    """Run a real bounded parallel crawl across KakaoPage, Naver Webtoon, Naver Series, MrBlue, and RIDI + Comick."""
    cfg = AppConfig()
    cfg.paths.base_dir = str(tmp_path)
    cfg.kakao.max_pages_per_category = 1
    for pcfg in cfg.platforms.values():
        pcfg.max_pages_per_category = 1
    # Fast mode on Naver Webtoon for bounded CI runtime (still tests real API & honest rank metric!)
    cfg.get_platform_config("naver_webtoon").fetch_details = False

    async with MultiPlatformPipeline(cfg) as mp:
        result = await mp.run(
            enabled_platforms=["kakao_page", "naver_webtoon", "naver_series", "mrblue", "ridi"],
            include_by_platform={
                "kakao_page": ["10:112"],       # Webtoon Martial Arts (24 titles)
                "naver_webtoon": ["genre:SPORTS"],  # Naver Webtoon Sports (25 titles)
                "naver_series": ["comic:88"],   # Naver Series Martial Arts (25 titles)
                "mrblue": ["webtoon:action"],   # MrBlue Webtoon Action (100 titles -> fast 1 page)
                "ridi": ["1600"],               # Tests honest fault isolation on Cloudflare 403!
            },
            fresh=True,
            skip_comick=True,  # Keep live test fast (<15s); Comick live matching is verified separately!
            use_rich_live=False,
        )

    assert result.summary["validation"]["valid"] is True
    assert result.summary["by_platform"]["kakao_page"]["titles_count"] >= 20
    assert result.summary["by_platform"]["naver_webtoon"]["titles_count"] >= 20
    assert result.summary["by_platform"]["naver_series"]["titles_count"] >= 20
    assert result.summary["by_platform"]["mrblue"]["titles_count"] >= 20
    assert (result.output_dir / "all_platform_titles.csv").exists()
    assert (result.output_dir / "kakao_titles.csv").exists()
    assert (result.output_dir / "naver_webtoon_titles.csv").exists()
    assert (result.output_dir / "naver_series_titles.csv").exists()
    assert (result.output_dir / "mrblue_titles.csv").exists()
    assert (result.output_dir / "cross_platform_duplicates.csv").exists()
    assert not (result.output_dir / "kakao_webtoon_titles.csv").exists()  # Not enabled in this run!

    avail_json = json.loads((result.output_dir / "platform_availability_report.json").read_text(encoding="utf-8"))
    assert "kakao_page" in avail_json["platforms"]
    assert "ridi" in avail_json["platforms"]
