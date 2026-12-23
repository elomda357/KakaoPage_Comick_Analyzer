"""Unit tests for dynamic KakaoPage category discovery and include/exclude selection."""

import json

import httpx
import pytest

from src.core.config import KakaoConfig
from src.database.models import Category
from src.kakao.categories import discover_categories, resolve_category_selection
from src.kakao.client import KakaoPageClient


def _sample_categories() -> list[Category]:
    return [
        Category("10:0", 10, 0, 82, "웹툰 - 전체", "Comic - All", None, 5000, True),
        Category("10:115", 10, 115, 82, "웹툰 - 판타지", "Comic - Fantasy", "10:0", 1500, False),
        Category("10:122", 10, 122, 82, "웹툰 - 액션", "Comic - Action", "10:0", 1000, False),
        Category("10:119", 10, 119, 82, "웹툰 - BL", "Comic - BL", "10:0", 1200, False),
        Category("10:121", 10, 121, 82, "웹툰 - 로맨스", "Comic - Romance", "10:0", 1300, False),
        Category("11:0", 11, 0, 84, "웹소설 - 전체", "Novel - All", None, 8000, True),
        Category("11:86", 11, 86, 84, "웹소설 - 판타지", "Novel - Fantasy", "11:0", 4000, False),
        Category("11:87", 11, 87, 84, "웹소설 - 무협", "Novel - Martial Arts", "11:0", 4000, False),
    ]


def test_resolve_single_and_multi_selection():
    cats = _sample_categories()
    resolved, excl = resolve_category_selection(cats, include_ids=["10:122"])
    assert [c.category_id for c in resolved] == ["10:122"]
    assert excl == []

    resolved, excl = resolve_category_selection(cats, include_ids=["10:115", "10:122", "11:87"])
    assert [c.category_id for c in resolved] == ["10:115", "10:122", "11:87"]


def test_resolve_root_with_exclusions():
    cats = _sample_categories()
    resolved, excl = resolve_category_selection(
        cats,
        include_ids=["10:0"],
        exclude_ids=["10:119", "10:121"],
    )
    assert [c.category_id for c in resolved] == ["10:115", "10:122"]
    assert excl == ["10:119", "10:121"]


def test_resolve_all_with_root_exclusion():
    cats = _sample_categories()
    resolved, excl = resolve_category_selection(
        cats,
        select_all=True,
        exclude_ids=["11:0", "10:119"],
    )
    assert [c.category_id for c in resolved] == ["10:115", "10:122", "10:121"]
    assert set(excl) == {"10:119", "11:0", "11:86", "11:87"}


async def test_discover_categories_dynamic_from_bff():
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/subtab/list"):
            payload = {
                "result_code": 0,
                "result": {
                    "menu": [
                        {
                            "uid": 10010,
                            "title": "웹툰",
                            "screen_list": [
                                {"uid": 51, "title": "지금핫한", "landing_type": None},
                                {
                                    "uid": 82,
                                    "title": "장르전체",
                                    "landing_type": "GENRE",
                                    "category_uid": 10,
                                    "translate_property": {"title": {"en": "All Comics", "ko": "장르전체"}},
                                },
                            ],
                        }
                    ]
                },
            }
            return httpx.Response(200, json=payload)

        if path.endswith("/landing/genre"):
            sub = request.url.params.get("subcategory_uid", "0")
            if sub == "0":
                return httpx.Response(
                    200,
                    json={
                        "result_code": 0,
                        "result": {
                            "total_count": 300,
                            "is_end": False,
                            "subcat_opt": [
                                {"name": "전체", "param": "0"},
                                {"name": "액션", "param": "122"},
                                {"name": "무협", "param": "112"},
                            ],
                            "list": [
                                {
                                    "series_id": 1,
                                    "title": "샘플",
                                    "translate_property": {"category": {"en": "Comic"}, "sub_category": {"en": "Action"}},
                                }
                            ],
                        },
                    },
                )
            en_name = "Action" if sub == "122" else "Martial Arts"
            return httpx.Response(
                200,
                json={
                    "result_code": 0,
                    "result": {
                        "total_count": 150,
                        "is_end": False,
                        "list": [
                            {
                                "series_id": 2,
                                "title": "샘플2",
                                "translate_property": {"category": {"en": "Comic"}, "sub_category": {"en": en_name}},
                            }
                        ],
                    },
                },
            )
        return httpx.Response(404, text=json.dumps({"error": "not found"}))

    cfg = KakaoConfig(requests_per_second=100.0, burst_size=20)
    async with KakaoPageClient(cfg, transport=httpx.MockTransport(handler)) as client:
        discovered = await discover_categories(client, concurrency=2)

    ids = [c.category_id for c in discovered]
    assert ids == ["10:0", "10:122", "10:112"]
    assert discovered[0].total_count_estimate == 300
    assert discovered[1].category_name == "웹툰 - 액션"
    assert discovered[1].category_name_en == "Comic - Action"
    assert discovered[2].category_name_en == "Comic - Martial Arts"
