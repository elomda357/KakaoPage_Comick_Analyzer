"""Dynamic KakaoPage category & genre discovery and selection/exclusion resolution."""

from __future__ import annotations

import asyncio
from typing import Iterable, Optional

from src.core.logger import get_logger
from src.database.models import Category
from src.kakao.client import KakaoPageClient

logger = get_logger("kakao.categories")

# Fallback English labels only used if Kakao's own translate_property is absent
_FALLBACK_KO_EN_MAP = {
    "웹툰": "Comic / Webtoon",
    "웹소설": "Web Novel",
    "책": "Book",
    "전체": "All",
    "판타지": "Fantasy",
    "현판": "Modern Fantasy",
    "드라마": "Drama",
    "로맨스": "Romance",
    "로판": "Romance Fantasy",
    "무협": "Martial Arts",
    "액션": "Action",
    "BL": "BL",
    "국내소설": "Korean Fiction",
    "해외소설": "International Fiction",
    "시/에세이": "Poetry / Essay",
    "경제경영": "Economy / Business",
    "자기계발": "Self-Help",
    "인문": "Humanities",
    "과학/IT": "Science / IT",
    "라이프": "Lifestyle",
    "학습/교양만화": "Educational Comics",
}


def _fallback_en(ko_name: str) -> str:
    return _FALLBACK_KO_EN_MAP.get(ko_name.strip(), "")


async def discover_categories(
    client: KakaoPageClient,
    *,
    concurrency: int = 3,
) -> list[Category]:
    """Dynamically discover all root categories and genre subcategories from KakaoPage.

    Steps:
    1. Call `/api/gateway/view/v2/subtab/list` to find every menu containing a `landing_type == "GENRE"` screen.
    2. For each discovered root `(category_uid, screen_uid)`, call `/api/gateway/view/v1/landing/genre`
       to read `subcat_opt` and total counts dynamically.
    3. Query page 0 of each subcategory concurrently to extract accurate `total_count` and Kakao's
       official English translation (`translate_property.sub_category.en`).
    """
    subtab_result = await client.get_subtab_list()
    menus = subtab_result.get("menu") or []

    genre_roots: list[dict[str, object]] = []
    seen_root_uids: set[int] = set()

    for menu in menus:
        menu_title = str(menu.get("title") or "").strip()
        screen_list = menu.get("screen_list") or []
        for screen in screen_list:
            if str(screen.get("landing_type") or "").upper() != "GENRE":
                continue
            cat_uid = screen.get("category_uid")
            screen_uid = screen.get("uid")
            if cat_uid is None or screen_uid is None:
                continue
            cat_uid_int = int(cat_uid)
            if cat_uid_int in seen_root_uids:
                continue
            seen_root_uids.add(cat_uid_int)

            # Extract official English label for root if provided
            tp = screen.get("translate_property") or {}
            root_en = ""
            if isinstance(tp, dict):
                title_tp = tp.get("title") or {}
                if isinstance(title_tp, dict):
                    root_en = str(title_tp.get("en") or "").strip()

            genre_roots.append(
                {
                    "category_uid": cat_uid_int,
                    "screen_uid": int(screen_uid),
                    "menu_title": menu_title or f"Category {cat_uid_int}",
                    "root_en": root_en or _fallback_en(menu_title),
                }
            )

    if not genre_roots:
        raise RuntimeError(
            "No GENRE screens discovered from KakaoPage subtab/list API. "
            "KakaoPage may have updated its navigation structure."
        )

    sem = asyncio.Semaphore(max(1, concurrency))
    discovered: list[Category] = []

    async def _discover_root(root_info: dict[str, object]) -> list[Category]:
        cat_uid = int(root_info["category_uid"])
        screen_uid = int(root_info["screen_uid"])
        menu_title = str(root_info["menu_title"])
        root_en_hint = str(root_info["root_en"])

        async with sem:
            root_page = await client.get_genre_page(
                category_uid=cat_uid,
                subcategory_uid=0,
                screen_uid=screen_uid,
                page=0,
                sort_type=client.config.default_sort_type,
                is_complete=client.config.completed_only,
            )

        # Refine root English name from first listing item's translate_property.category.en if available
        root_items = root_page.get("list") or []
        if root_items:
            tp_cat = (root_items[0].get("translate_property") or {}).get("category") or {}
            if isinstance(tp_cat, dict) and tp_cat.get("en"):
                root_en_hint = str(tp_cat["en"]).strip()

        root_id = f"{cat_uid}:0"
        root_total = root_page.get("total_count")
        cats: list[Category] = [
            Category(
                category_id=root_id,
                category_uid=cat_uid,
                subcategory_uid=0,
                screen_uid=screen_uid,
                category_name=f"{menu_title} - 전체",
                category_name_en=f"{root_en_hint} - All" if root_en_hint else "All",
                parent_category_id=None,
                total_count_estimate=int(root_total) if isinstance(root_total, int) else None,
                is_root=True,
            )
        ]

        subcat_opts = root_page.get("subcat_opt") or []

        async def _probe_subcat(opt: dict[str, object]) -> Optional[Category]:
            param = str(opt.get("param") or "").strip()
            name = str(opt.get("name") or "").strip()
            if not param or param == "0":
                return None
            try:
                sub_uid = int(param)
            except ValueError:
                return None

            async with sem:
                sub_page = await client.get_genre_page(
                    category_uid=cat_uid,
                    subcategory_uid=sub_uid,
                    screen_uid=screen_uid,
                    page=0,
                    sort_type=client.config.default_sort_type,
                    is_complete=client.config.completed_only,
                )

            sub_en = ""
            sub_items = sub_page.get("list") or []
            if sub_items:
                tp_sub = (sub_items[0].get("translate_property") or {}).get("sub_category") or {}
                if isinstance(tp_sub, dict) and tp_sub.get("en"):
                    sub_en = str(tp_sub["en"]).strip()
            if not sub_en:
                sub_en = _fallback_en(name)

            sub_total = sub_page.get("total_count")
            full_en = f"{root_en_hint} - {sub_en}" if (root_en_hint and sub_en) else (sub_en or root_en_hint)
            return Category(
                category_id=f"{cat_uid}:{sub_uid}",
                category_uid=cat_uid,
                subcategory_uid=sub_uid,
                screen_uid=screen_uid,
                category_name=f"{menu_title} - {name}",
                category_name_en=full_en,
                parent_category_id=root_id,
                total_count_estimate=int(sub_total) if isinstance(sub_total, int) else None,
                is_root=False,
            )

        sub_results = await asyncio.gather(*(_probe_subcat(opt) for opt in subcat_opts))
        for sc in sub_results:
            if sc is not None:
                cats.append(sc)
        return cats

    root_batches = await asyncio.gather(*(_discover_root(r) for r in genre_roots))
    for batch in root_batches:
        discovered.extend(batch)

    logger.info(
        f"Dynamically discovered {len(discovered)} KakaoPage categories across {len(genre_roots)} root sections",
        extra={"structured": {"total_categories": len(discovered), "root_count": len(genre_roots)}},
    )
    return discovered


def resolve_category_selection(
    all_categories: list[Category],
    include_ids: Optional[Iterable[str]] = None,
    exclude_ids: Optional[Iterable[str]] = None,
    *,
    select_all: bool = False,
) -> tuple[list[Category], list[str]]:
    """Resolve complex include/exclude category combinations into concrete leaf categories.

    Rules:
    - If `select_all=True` (or `include_ids` contains `"ALL"`), starts with all leaf subcategories
      (falling back to root if a root has no discovered subcategories).
    - If a root category ID (e.g. `"10:0"` for all Webtoons) is included, expands to its child
      subcategories unless it has no children.
    - If a root category ID is in `exclude_ids`, excludes that root AND all of its children.
    - If specific subcategory IDs are in `exclude_ids`, removes them even if their parent root was included.
    - Preserves original category order and returns `(resolved_categories, normalized_excluded_ids)`.
    """
    by_id: dict[str, Category] = {c.category_id: c for c in all_categories}
    children_by_parent: dict[str, list[Category]] = {}
    for c in all_categories:
        if c.parent_category_id:
            children_by_parent.setdefault(c.parent_category_id, []).append(c)

    raw_includes = [str(x).strip() for x in (include_ids or []) if str(x).strip()]
    raw_excludes = [str(x).strip() for x in (exclude_ids or []) if str(x).strip()]

    # Build complete excluded set (expanding excluded roots to their children)
    excluded_set: set[str] = set()
    for exc_id in raw_excludes:
        if exc_id not in by_id:
            logger.warning(f"Excluded category ID not found in discovered catalog: {exc_id}")
            continue
        excluded_set.add(exc_id)
        for child in children_by_parent.get(exc_id, []):
            excluded_set.add(child.category_id)

    # Build included set
    included_ids: list[str] = []
    if select_all or any(x.upper() == "ALL" for x in raw_includes):
        for c in all_categories:
            if c.is_root and children_by_parent.get(c.category_id):
                continue
            included_ids.append(c.category_id)
    else:
        for inc_id in raw_includes:
            if inc_id not in by_id:
                logger.warning(f"Selected category ID not found in discovered catalog: {inc_id}")
                continue
            cat = by_id[inc_id]
            kids = children_by_parent.get(cat.category_id, [])
            if cat.is_root and kids:
                # Expand root into concrete subcategories so exclusions work cleanly
                # and each genre preserves accurate subcategory labels.
                for child in kids:
                    if child.category_id not in included_ids:
                        included_ids.append(child.category_id)
            else:
                if cat.category_id not in included_ids:
                    included_ids.append(cat.category_id)

    resolved = [by_id[cid] for cid in included_ids if cid not in excluded_set and cid in by_id]
    return resolved, sorted(excluded_set)
