"""Parsers transforming KakaoPage BFF JSON items and detail overviews into KakaoTitle records."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from src.database.models import Category, KakaoTitle
from src.kakao.popularity import parse_view_count
from src.utils.normalization import clean_whitespace


def parse_genre_item(
    item: dict[str, Any],
    *,
    category: Category,
    web_url: str = "https://page.kakao.com",
    discovery_timestamp: Optional[str] = None,
) -> Optional[KakaoTitle]:
    """Parse a single series dict from `/api/gateway/view/v1/landing/genre` into KakaoTitle."""
    if not isinstance(item, dict):
        return None

    series_id = item.get("series_id") or item.get("id")
    raw_title = item.get("title")
    if series_id is None or not raw_title:
        return None

    kakao_id = str(series_id).strip()
    korean_title = clean_whitespace(str(raw_title))
    if not kakao_id or not korean_title:
        return None

    # Extract view count ONLY from view_count fields (never ratings, likes, or comments)
    service_prop = item.get("service_property") or {}
    raw_vc_val = service_prop.get("view_count") if isinstance(service_prop, dict) else None
    view_count_raw, view_count = parse_view_count(raw_vc_val)

    # Derive accurate category & subcategory metadata from item if present, falling back to queried Category
    root_uid = item.get("category_uid")
    sub_uid = item.get("sub_category_uid")
    root_uid_int = int(root_uid) if root_uid is not None else category.category_uid
    sub_uid_int = int(sub_uid) if sub_uid is not None else category.subcategory_uid

    item_cat_ko = str(item.get("category") or "").strip()
    item_sub_ko = str(item.get("sub_category") or "").strip()
    tp = item.get("translate_property") or {}
    item_cat_en = ""
    item_sub_en = ""
    if isinstance(tp, dict):
        cat_tp = tp.get("category") or {}
        sub_tp = tp.get("sub_category") or {}
        if isinstance(cat_tp, dict):
            item_cat_en = str(cat_tp.get("en") or "").strip()
        if isinstance(sub_tp, dict):
            item_sub_en = str(sub_tp.get("en") or "").strip()

    if item_cat_ko and item_sub_ko:
        cat_name = f"{item_cat_ko} - {item_sub_ko}"
    else:
        cat_name = category.category_name

    if item_cat_en and item_sub_en:
        cat_name_en = f"{item_cat_en} - {item_sub_en}"
    else:
        cat_name_en = category.category_name_en

    effective_cat_id = f"{root_uid_int}:{sub_uid_int}"

    # Completion status: KakaoPage uses on_issue == "N" for completed works, "Y" for ongoing
    on_issue = item.get("on_issue")
    is_completed: Optional[bool] = None
    if isinstance(on_issue, str):
        if on_issue.upper() == "N":
            is_completed = True
        elif on_issue.upper() == "Y":
            is_completed = False

    age_grade = item.get("age_grade")
    age_grade_int = int(age_grade) if isinstance(age_grade, int) else None

    authors = clean_whitespace(str(item.get("authors") or ""))
    base_web = web_url.rstrip("/")
    kakao_url = f"{base_web}/content/{kakao_id}"

    ts = discovery_timestamp or datetime.now(timezone.utc).isoformat()
    return KakaoTitle(
        kakao_id=kakao_id,
        korean_title=korean_title,
        kakao_url=kakao_url,
        category_id=effective_cat_id,
        category_name=cat_name,
        category_name_en=cat_name_en,
        root_category_uid=root_uid_int,
        sub_category_uid=sub_uid_int,
        alternative_titles=[],
        authors=authors,
        view_count_raw=view_count_raw,
        view_count=view_count,
        episode_count=None,
        is_completed=is_completed,
        age_grade=age_grade_int,
        discovery_timestamp=ts,
        category_ids=[effective_cat_id],
        category_labels=[f"{cat_name} ({cat_name_en})" if cat_name_en else cat_name],
    )


def enrich_title_from_overview(title: KakaoTitle, overview_result: dict[str, Any]) -> KakaoTitle:
    """Enrich an existing KakaoTitle using `/api/gateway/api/v1/content/overview` response."""
    content = overview_result.get("content")
    if not isinstance(content, dict):
        return title

    service_prop = content.get("service_property") or {}
    if isinstance(service_prop, dict) and service_prop.get("view_count") is not None:
        vc_raw, vc_int = parse_view_count(service_prop.get("view_count"))
        if vc_int is not None:
            title.view_count_raw = vc_raw
            title.view_count = vc_int

    on_sale_count = content.get("on_sale_count")
    if isinstance(on_sale_count, int) and on_sale_count >= 0:
        title.episode_count = on_sale_count

    authors = clean_whitespace(str(content.get("authors") or ""))
    if authors:
        title.authors = authors

    on_issue = content.get("on_issue")
    if isinstance(on_issue, str):
        if on_issue.upper() == "N":
            title.is_completed = True
        elif on_issue.upper() == "Y":
            title.is_completed = False

    # If a related webtoon/webnovel exists with a slightly different title, record as alternative title
    related = overview_result.get("related_series")
    if isinstance(related, dict):
        rel_item = related.get("item")
        if isinstance(rel_item, dict):
            rel_title = clean_whitespace(str(rel_item.get("title") or ""))
            if rel_title and rel_title != title.korean_title and rel_title not in title.alternative_titles:
                title.alternative_titles.append(rel_title)

    return title
