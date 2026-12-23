"""Unit tests for the 5-stage Comick title matching engine and coverage classifier."""

import httpx
import pytest

from src.comick.client import ComickClient
from src.comick.matching import (
    apply_detail_verification,
    classify_match,
    extract_kakao_ids_from_comick_detail,
    score_candidate,
)
from src.comick.search import ComickComparator
from src.core.config import AppConfig, MatchingConfig
from src.database.database import AnalyzerDatabase
from src.database.models import KakaoTitle


def _make_title(
    kakao_id: str = "50866481",
    korean_title: str = "나 혼자만 레벨업",
    alts: list[str] | None = None,
    episode_count: int | None = None,
) -> KakaoTitle:
    return KakaoTitle(
        kakao_id=kakao_id,
        korean_title=korean_title,
        kakao_url=f"https://page.kakao.com/content/{kakao_id}",
        category_id="10:115",
        category_name="웹툰 - 판타지",
        category_name_en="Comic - Fantasy",
        root_category_uid=10,
        sub_category_uid=115,
        alternative_titles=alts or [],
        view_count_raw="797075299",
        view_count=797_075_299,
        episode_count=episode_count,
    )


def test_stage1_exact_and_kakao_id_verification():
    title = _make_title()
    comic = {
        "id": 27095,
        "hid": "71gMd0vF",
        "slug": "00-solo-leveling",
        "title": "Solo Leveling",
        "country": "kr",
        "last_chapter": 200.5,
        "md_titles": [
            {"title": "Solo Leveling", "lang": "en", "is_default": True},
            {"title": "나 혼자만 레벨업", "lang": "ko", "is_default": False},
        ],
    }
    cand = score_candidate(title, comic)
    assert cand.score == 100.0
    assert cand.stage == "stage1_exact_title"

    detail = {
        "comic": {
            "id": 27095,
            "hid": "71gMd0vF",
            "slug": "00-solo-leveling",
            "title": "Solo Leveling",
            "chapter_count": 3258,
            "last_chapter": 200.5,
            "translation_completed": True,
            "links": {
                "urls": {
                    "raw": [{"url": "https://page.kakao.com/content/50866481", "lang": "ko"}]
                }
            },
            "md_titles": comic["md_titles"],
        },
        "langList": ["en", "ko"],
    }
    assert extract_kakao_ids_from_comick_detail(detail) == {"50866481"}
    apply_detail_verification(cand, title, detail)
    assert cand.kakao_id_verified is True
    assert cand.stage == "stage1_kakao_id_link"

    chapters = {
        "total": 817,
        "chapters": [
            {"chap": "200.5", "lang": "en", "group_name": ["asurascans"], "md_chapters_groups": [{"md_groups": {"title": "Asura"}}]}
        ],
    }
    res = classify_match(
        title,
        [cand],
        matching_config=MatchingConfig(),
        detail_payload=detail,
        en_chapters_payload=chapters,
    )
    assert res.comick_status_bucket == "Found"
    assert res.match_status == "Found - Chapters Available"
    assert res.latest_chapter == "200.5"
    assert "asurascans" in res.scanlation_groups
    assert "Asura" in res.scanlation_groups
    assert res.comick_url == "https://comick.dev/comic/00-solo-leveling"


def test_stage2_edition_tag_stripped_and_stage3_normalized():
    t_ed = _make_title("70833316", "아이는 갖고 싶어 [19세 완전판]")
    c_ed = {"id": 1, "hid": "abc", "slug": "i-want-a-baby", "title": "아이는 갖고 싶어", "md_titles": [{"title": "I Want a Baby", "lang": "en", "is_default": True}]}
    cand_ed = score_candidate(t_ed, c_ed)
    assert cand_ed.score >= 95.0
    assert cand_ed.stage == "stage2_edition_stripped_exact"

    t_norm = _make_title("12345", "전독시:  세계의 끝!")
    c_norm = {"id": 2, "hid": "def", "slug": "orv-end", "title": "전독시세계의끝", "md_titles": []}
    cand_norm = score_candidate(t_norm, c_norm)
    assert cand_norm.score >= 95.0
    assert cand_norm.stage == "stage3_normalized_exact"


def test_stage4_and_stage5_uncertain_and_not_found():
    title = _make_title("999", "잠들지 않은 바다의 기사단")
    c_fuzzy = {"id": 3, "hid": "ghi", "slug": "sleepless-sea", "title": "잠들지 않은 바다의 기사", "md_titles": []}
    cand = score_candidate(title, c_fuzzy)
    assert 70.0 <= cand.score < 95.0

    res = classify_match(title, [cand], matching_config=MatchingConfig())
    assert res.comick_status_bucket == "Uncertain"
    assert res.match_status == "Uncertain - Manual Verification"
    assert res.uncertainty_reason != ""

    c_unrelated = {"id": 4, "hid": "xyz", "slug": "other", "title": "전혀 다른 만화 제목", "md_titles": []}
    cand_bad = score_candidate(title, c_unrelated)
    res_nf = classify_match(title, [cand_bad], matching_config=MatchingConfig())
    assert res_nf.comick_status_bucket == "Not Found"
    assert res_nf.match_status == "Not found on Comick"


def test_coverage_no_chapters_and_incomplete_coverage():
    title = _make_title("555", "회귀자 사용설명서", episode_count=250)
    comic = {"id": 10, "hid": "h10", "slug": "reg-manual", "title": "회귀자 사용설명서", "md_titles": []}
    cand = score_candidate(title, comic)

    # Case 2: Found but 0 chapters available
    res_no_ch = classify_match(
        title,
        [cand],
        matching_config=MatchingConfig(),
        detail_payload={"comic": {"id": 10, "hid": "h10", "slug": "reg-manual", "title": "회귀자 사용설명서", "chapter_count": 0, "last_chapter": None}, "langList": []},
        en_chapters_payload={"total": 0, "chapters": []},
        all_chapters_payload={"total": 0, "chapters": []},
    )
    assert res_no_ch.comick_status_bucket == "Found"
    assert res_no_ch.match_status == "Found - No Chapters Available"

    # Case 3a: Chapters exist in another language (pt-br) but 0 English chapters
    res_no_en = classify_match(
        title,
        [cand],
        matching_config=MatchingConfig(),
        preferred_language="en",
        detail_payload={"comic": {"id": 10, "hid": "h10", "slug": "reg-manual", "title": "회귀자 사용설명서", "chapter_count": 40, "last_chapter": 40, "translation_completed": False}, "langList": ["pt-br"]},
        en_chapters_payload={"total": 0, "chapters": []},
        all_chapters_payload={"total": 40, "chapters": [{"chap": "40", "lang": "pt-br", "group_name": ["BRScans"]}]},
    )
    assert res_no_en.match_status == "Found - Incomplete Coverage"

    # Case 3b: English chapters lag KakaoPage episode count by > 20% (50 vs 250)
    res_lag = classify_match(
        title,
        [cand],
        matching_config=MatchingConfig(),
        preferred_language="en",
        detail_payload={"comic": {"id": 10, "hid": "h10", "slug": "reg-manual", "title": "회귀자 사용설명서", "chapter_count": 50, "last_chapter": 50, "translation_completed": False}, "langList": ["en"]},
        en_chapters_payload={"total": 50, "chapters": [{"chap": "50", "lang": "en", "group_name": ["TestScans"]}]},
    )
    assert res_lag.match_status == "Found - Incomplete Coverage"


async def test_comparator_promotes_kakao_id_match_and_caches_in_db(tmp_path):
    """Verify ComickComparator queries once, promotes exact kakao_id candidate, and serves subsequent run from SQLite cache."""
    calls = {"search": 0, "detail": 0, "chapters": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1.0/search":
            calls["search"] += 1
            return httpx.Response(
                200,
                json=[
                    {"id": 1, "hid": "wrong1", "slug": "wrong-entry", "title": "테스트 작품", "last_chapter": 10, "md_titles": []},
                    {"id": 2, "hid": "right2", "slug": "right-entry", "title": "테스트 작품", "last_chapter": 50, "md_titles": []},
                ],
            )
        if path == "/comic/wrong-entry":
            calls["detail"] += 1
            return httpx.Response(200, json={"comic": {"id": 1, "hid": "wrong1", "slug": "wrong-entry", "title": "테스트 작품", "links": {"urls": {"raw": [{"url": "https://page.kakao.com/content/11111"}]}}}, "langList": ["en"]})
        if path == "/comic/right-entry":
            calls["detail"] += 1
            return httpx.Response(200, json={"comic": {"id": 2, "hid": "right2", "slug": "right-entry", "title": "테스트 작품", "chapter_count": 50, "last_chapter": 50, "links": {"urls": {"raw": [{"url": "https://page.kakao.com/content/77777"}]}}}, "langList": ["en"]})
        if path == "/comic/right2/chapters":
            calls["chapters"] += 1
            return httpx.Response(200, json={"total": 50, "chapters": [{"chap": "50", "lang": "en", "group_name": ["GoodScans"]}]})
        return httpx.Response(404)

    cfg = AppConfig()
    cfg.comick.requests_per_second = 200.0
    cfg.comick.burst_size = 50
    t = _make_title("77777", "테스트 작품")

    async with AnalyzerDatabase(tmp_path / "comick.db") as db:
        async with ComickClient(cfg.comick, transport=httpx.MockTransport(handler)) as client:
            comp = ComickComparator(cfg, db, client=client)
            res1 = await comp.compare_titles([t])
            assert res1["77777"].comick_slug == "right-entry"
            assert res1["77777"].kakao_id_verified is True
            assert res1["77777"].latest_chapter == "50"
            assert calls["search"] == 1

            # Second run must use SQLite cache without calling Comick API again
            res2 = await comp.compare_titles([t], refresh=False)
            assert res2["77777"].comick_slug == "right-entry"
            assert calls["search"] == 1


async def test_comparator_graceful_fallback_on_detail_403(tmp_path):
    """If optional /comic/{slug} returns HTTP 403 (Cloudflare gate), fall back cleanly to /v1.0/search data."""
    detail_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1.0/search":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 27095,
                        "hid": "71gMd0vF",
                        "slug": "00-solo-leveling",
                        "title": "나 혼자만 레벨업",
                        "country": "kr",
                        "last_chapter": 200.5,
                        "translation_completed": True,
                        "md_titles": [{"title": "Solo Leveling", "lang": "en", "is_default": True}],
                    }
                ],
            )
        detail_calls["count"] += 1
        return httpx.Response(403, text="<html><title>Just a moment...</title></html>")

    cfg = AppConfig()
    cfg.comick.requests_per_second = 200.0
    cfg.comick.burst_size = 50
    t1 = _make_title("50866481", "나 혼자만 레벨업")
    t2 = _make_title("50866482", "나 혼자만 레벨업")

    async with AnalyzerDatabase(tmp_path / "cf403.db") as db:
        async with ComickClient(cfg.comick, transport=httpx.MockTransport(handler)) as client:
            comp = ComickComparator(cfg, db, client=client)
            res = await comp.compare_titles([t1, t2], refresh=True)

    assert comp.detail_enrichment_restricted is True
    assert detail_calls["count"] == 1  # Circuit breaker stopped hitting 403 endpoint after first hit!
    assert res["50866481"].comick_status_bucket == "Found"
    assert res["50866481"].match_status == "Found - Chapters Available"
    assert res["50866481"].comick_title == "Solo Leveling"
    assert res["50866481"].latest_chapter == "200.5"
    assert res["50866481"].scanlation_groups == []  # Never fabricated!

