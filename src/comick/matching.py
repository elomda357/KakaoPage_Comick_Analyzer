"""5-Stage Title Matching Engine & Translation Coverage Classifier for KakaoPage <-> Comick.dev."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from rapidfuzz import fuzz

from src.core.config import MatchingConfig
from src.database.models import ComickResult, KakaoTitle
from src.utils.normalization import (
    clean_whitespace,
    normalize_basic,
    normalize_strict,
    strip_edition_tags,
)

_KAKAO_URL_ID_PATTERN = re.compile(r"page\.kakao\.com/(?:content|home\?seriesId=)/?(\d+)", re.IGNORECASE)
_CHAPTER_NUM_PATTERN = re.compile(r"(\d+(?:\.\d+)?)")


@dataclass
class CandidateMatch:
    """Scored candidate returned from evaluating a single Comick entry against a KakaoTitle."""

    comic: dict[str, Any]
    score: float
    stage: str
    matched_kakao_text: str
    matched_comick_text: str
    comick_alt_titles: list[str] = field(default_factory=list)
    kakao_id_verified: bool = False
    conflicting_kakao_ids: list[str] = field(default_factory=list)


def extract_comick_titles(comic: dict[str, Any]) -> tuple[str, list[str]]:
    """Return `(primary_display_title, all_deduplicated_titles)` for a Comick comic object."""
    primary = clean_whitespace(str(comic.get("title") or ""))
    titles: list[str] = []
    if primary:
        titles.append(primary)

    # Prefer default English title as clean display title if present in md_titles
    default_en: Optional[str] = None
    any_en: Optional[str] = None
    md_titles = comic.get("md_titles") or []
    if isinstance(md_titles, list):
        for entry in md_titles:
            if not isinstance(entry, dict):
                continue
            t = clean_whitespace(str(entry.get("title") or ""))
            if not t:
                continue
            if t not in titles:
                titles.append(t)
            lang = str(entry.get("lang") or "").lower()
            if lang == "en":
                if entry.get("is_default") and default_en is None:
                    default_en = t
                if any_en is None:
                    any_en = t

    display_title = default_en or any_en or (primary if primary else (titles[0] if titles else ""))
    return display_title, titles


def extract_kakao_ids_from_comick_detail(detail_payload: Optional[dict[str, Any]]) -> set[str]:
    """Extract all KakaoPage series IDs linked inside Comick `/comic/{slug}` raw external links."""
    if not isinstance(detail_payload, dict):
        return set()
    comic = detail_payload.get("comic")
    if not isinstance(comic, dict):
        return set()
    links = comic.get("links")
    if not isinstance(links, dict):
        return set()

    urls: list[str] = []
    raw_single = links.get("raw")
    if isinstance(raw_single, str):
        urls.append(raw_single)

    urls_block = links.get("urls")
    if isinstance(urls_block, dict):
        for key in ("raw", "othertl", "engtl"):
            entries = urls_block.get(key)
            if isinstance(entries, list):
                for item in entries:
                    if isinstance(item, str):
                        urls.append(item)
                    elif isinstance(item, dict) and isinstance(item.get("url"), str):
                        urls.append(item["url"])

    found_ids: set[str] = set()
    for u in urls:
        for match in _KAKAO_URL_ID_PATTERN.finditer(u):
            found_ids.add(match.group(1))
    return found_ids


def _fuzzy_similarity(a: str, b: str) -> float:
    """Compute guarded composite RapidFuzz similarity (0..100) resistant to short-substring false positives."""
    if not a or not b:
        return 0.0
    if a == b:
        return 100.0

    ratio = float(fuzz.ratio(a, b))
    token_sort = float(fuzz.token_sort_ratio(a, b))
    w_ratio = float(fuzz.WRatio(a, b))

    # Guard against WRatio inflating score via partial substring match on mismatched lengths
    len_a, len_b = len(a), len(b)
    length_ratio = min(len_a, len_b) / max(len_a, len_b)
    if length_ratio < 0.65:
        composite = (0.70 * ratio) + (0.30 * token_sort)
    else:
        composite = (0.50 * ratio) + (0.30 * token_sort) + (0.20 * w_ratio)

    # Extra guard for very short titles (<=3 chars) where 1 character difference is huge
    if min(len_a, len_b) <= 3 and a != b:
        composite = min(composite, ratio)

    return round(min(94.9, composite), 2)


def score_candidate(title: KakaoTitle, comic: dict[str, Any]) -> CandidateMatch:
    """Evaluate Stages 1-4 of the matching engine for a single Comick search candidate."""
    display_title, comick_titles = extract_comick_titles(comic)
    if not comick_titles:
        return CandidateMatch(
            comic=comic,
            score=0.0,
            stage="none",
            matched_kakao_text=title.korean_title,
            matched_comick_text="",
            comick_alt_titles=[],
        )

    kakao_raw = clean_whitespace(title.korean_title)
    kakao_stripped = strip_edition_tags(kakao_raw)
    kakao_alts = [clean_whitespace(a) for a in title.alternative_titles if clean_whitespace(a)]

    kakao_raw_basic = normalize_basic(kakao_raw)
    kakao_raw_strict = normalize_strict(kakao_raw)
    kakao_stripped_basic = normalize_basic(kakao_stripped)
    kakao_stripped_strict = normalize_strict(kakao_stripped)

    best_score = 0.0
    best_stage = "stage4_fuzzy"
    best_k = kakao_raw
    best_c = display_title

    def _consider(score: float, stage: str, k_txt: str, c_txt: str) -> None:
        nonlocal best_score, best_stage, best_k, best_c
        if score > best_score:
            best_score = score
            best_stage = stage
            best_k = k_txt
            best_c = c_txt

    for c_title in comick_titles:
        c_basic = normalize_basic(c_title)
        c_strict = normalize_strict(c_title)
        c_stripped = strip_edition_tags(c_title)
        c_stripped_basic = normalize_basic(c_stripped)
        c_stripped_strict = normalize_strict(c_stripped)

        # Stage 1: Exact original Korean title match
        if kakao_raw_basic and kakao_raw_basic == c_basic:
            _consider(100.0, "stage1_exact_title", kakao_raw, c_title)
            continue

        # Stage 2a: Alternative-title exact match
        for alt in kakao_alts:
            if normalize_basic(alt) == c_basic:
                _consider(98.0, "stage2_alt_title_exact", alt, c_title)

        # Stage 2b: Edition-tag-stripped exact match (e.g. "[19세 완전판]" or "[단행본]")
        if kakao_stripped_basic and (
            kakao_stripped_basic == c_basic or kakao_stripped_basic == c_stripped_basic
        ):
            _consider(96.5, "stage2_edition_stripped_exact", kakao_stripped, c_title)
            continue

        # Stage 3: Deep normalized exact match (punctuation / spacing / hyphens / Unicode stripped)
        if kakao_raw_strict and kakao_raw_strict == c_strict:
            _consider(95.5, "stage3_normalized_exact", kakao_raw, c_title)
            continue
        if kakao_stripped_strict and (
            kakao_stripped_strict == c_strict or kakao_stripped_strict == c_stripped_strict
        ):
            _consider(95.0, "stage3_normalized_edition_exact", kakao_stripped, c_title)
            continue
        for alt in kakao_alts:
            alt_strict = normalize_strict(alt)
            if alt_strict and alt_strict == c_strict:
                _consider(95.0, "stage3_alt_normalized_exact", alt, c_title)

        # Stage 4: RapidFuzz similarity on basic and strict normalized forms
        sim_basic = _fuzzy_similarity(kakao_stripped_basic or kakao_raw_basic, c_stripped_basic or c_basic)
        sim_strict = _fuzzy_similarity(kakao_stripped_strict or kakao_raw_strict, c_stripped_strict or c_strict)
        sim = max(sim_basic, sim_strict)
        _consider(sim, "stage4_fuzzy", kakao_stripped or kakao_raw, c_title)

        for alt in kakao_alts:
            alt_sim = max(
                _fuzzy_similarity(normalize_basic(alt), c_basic),
                _fuzzy_similarity(normalize_strict(alt), c_strict),
            )
            _consider(alt_sim, "stage4_alt_fuzzy", alt, c_title)

    return CandidateMatch(
        comic=comic,
        score=round(best_score, 2),
        stage=best_stage,
        matched_kakao_text=best_k,
        matched_comick_text=best_c,
        comick_alt_titles=comick_titles,
    )


def apply_detail_verification(
    candidate: CandidateMatch,
    title: KakaoTitle,
    detail_payload: Optional[dict[str, Any]],
) -> CandidateMatch:
    """Upgrade or flag a candidate using Comick `/comic/{slug}` raw KakaoPage ID links."""
    if not detail_payload:
        return candidate

    linked_ids = extract_kakao_ids_from_comick_detail(detail_payload)
    if not linked_ids:
        return candidate

    if title.kakao_id in linked_ids:
        candidate.score = 100.0
        candidate.stage = "stage1_kakao_id_link"
        candidate.kakao_id_verified = True
        return candidate

    # If Comick links to DIFFERENT KakaoPage ID(s) and this is a webtoon (not webnovel adaptation),
    # record conflict so uncertain/ambiguous matches are flagged for manual review.
    candidate.conflicting_kakao_ids = sorted(linked_ids)
    if candidate.score < 100.0 or title.root_category_uid == 10:
        # Note: a KakaoPage edition like [19세 완전판] or [단행본] can have a different series_id
        # from the regular edition on KakaoPage while still being the same comic on Comick.
        # Keep high-scoring edition matches unless the title itself was fuzzy.
        if candidate.stage.startswith("stage4_"):
            candidate.score = min(candidate.score, 84.0)
    return candidate


def _parse_numeric_chapter(chap: Optional[str | int | float]) -> Optional[float]:
    if chap is None:
        return None
    if isinstance(chap, (int, float)):
        return float(chap)
    m = _CHAPTER_NUM_PATTERN.search(str(chap))
    return float(m.group(1)) if m else None


def extract_chapters_summary(
    *,
    detail_payload: Optional[dict[str, Any]],
    en_chapters_payload: Optional[dict[str, Any]],
    all_chapters_payload: Optional[dict[str, Any]],
    search_comic: dict[str, Any],
) -> dict[str, Any]:
    """Consolidate latest chapter, chapter count, languages, and scanlation groups truthfully."""
    comic_obj = (detail_payload or {}).get("comic") if isinstance(detail_payload, dict) else None
    if not isinstance(comic_obj, dict):
        comic_obj = search_comic

    lang_list: list[str] = []
    if isinstance(detail_payload, dict) and isinstance(detail_payload.get("langList"), list):
        lang_list = [str(x) for x in detail_payload["langList"] if x]

    total_chapter_count = comic_obj.get("chapter_count")
    if not isinstance(total_chapter_count, int):
        if isinstance(all_chapters_payload, dict) and isinstance(all_chapters_payload.get("total"), int):
            total_chapter_count = all_chapters_payload["total"]
        else:
            total_chapter_count = None

    en_total: Optional[int] = None
    if isinstance(en_chapters_payload, dict) and isinstance(en_chapters_payload.get("total"), int):
        en_total = en_chapters_payload["total"]

    # Choose best chapter list to extract latest chapter and scanlation groups (prefer English, fallback all)
    chosen_chapters: list[dict[str, Any]] = []
    if isinstance(en_chapters_payload, dict) and en_chapters_payload.get("chapters"):
        chosen_chapters = [c for c in en_chapters_payload["chapters"] if isinstance(c, dict)]
    elif isinstance(all_chapters_payload, dict) and all_chapters_payload.get("chapters"):
        chosen_chapters = [c for c in all_chapters_payload["chapters"] if isinstance(c, dict)]

    latest_chapter: Optional[str] = None
    groups_seen: list[str] = []

    best_chap_num = -1.0
    for ch in chosen_chapters:
        ch_str = ch.get("chap")
        if ch_str is not None and str(ch_str).strip():
            num = _parse_numeric_chapter(ch_str)
            if num is not None and num > best_chap_num:
                best_chap_num = num
                latest_chapter = str(ch_str).strip()
            elif latest_chapter is None:
                latest_chapter = str(ch_str).strip()

        # Collect scanlation group names from both group_name and md_chapters_groups
        g_names = ch.get("group_name") or []
        if isinstance(g_names, list):
            for g in g_names:
                gs = clean_whitespace(str(g))
                if gs and gs not in groups_seen:
                    groups_seen.append(gs)

        md_groups = ch.get("md_chapters_groups") or []
        if isinstance(md_groups, list):
            for entry in md_groups:
                if isinstance(entry, dict):
                    g_obj = entry.get("md_groups")
                    if isinstance(g_obj, dict) and g_obj.get("title"):
                        gs = clean_whitespace(str(g_obj["title"]))
                        if gs and gs not in groups_seen:
                            groups_seen.append(gs)

    if latest_chapter is None and comic_obj.get("last_chapter") is not None:
        latest_chapter = str(comic_obj["last_chapter"]).strip()

    translation_completed = comic_obj.get("translation_completed")
    if not isinstance(translation_completed, bool):
        translation_completed = None

    return {
        "latest_chapter": latest_chapter,
        "chapter_count": total_chapter_count,
        "en_chapter_count": en_total,
        "translation_completed": translation_completed,
        "available_languages": lang_list,
        "scanlation_groups": groups_seen[:15],
    }


def classify_match(
    title: KakaoTitle,
    ranked_candidates: list[CandidateMatch],
    *,
    matching_config: MatchingConfig,
    web_base_url: str = "https://comick.dev",
    preferred_language: str = "en",
    detail_payload: Optional[dict[str, Any]] = None,
    en_chapters_payload: Optional[dict[str, Any]] = None,
    all_chapters_payload: Optional[dict[str, Any]] = None,
) -> ComickResult:
    """Stage 5: Classify best candidate into Found / Not Found / Uncertain and detailed coverage status."""
    now_iso = datetime.now(timezone.utc).isoformat()

    if not ranked_candidates or ranked_candidates[0].score < matching_config.possible_match_threshold:
        best_score = ranked_candidates[0].score if ranked_candidates else 0.0
        return ComickResult(
            kakao_id=title.kakao_id,
            match_status="Not found on Comick",
            comick_status_bucket="Not Found",
            match_score=best_score,
            match_stage="no_reliable_match",
            verification_timestamp=now_iso,
        )

    best = ranked_candidates[0]
    second = ranked_candidates[1] if len(ranked_candidates) > 1 else None
    comic = best.comic
    detail_comic = (detail_payload or {}).get("comic") if isinstance(detail_payload, dict) else None
    merged_comic = detail_comic if isinstance(detail_comic, dict) else comic

    display_title, all_alts = extract_comick_titles(merged_comic)
    slug = str(merged_comic.get("slug") or comic.get("slug") or "").strip() or None
    hid = str(merged_comic.get("hid") or comic.get("hid") or "").strip() or None
    cid = merged_comic.get("id") or comic.get("id")
    comick_id = str(cid) if cid is not None else hid
    comick_url = f"{web_base_url.rstrip('/')}/comic/{slug}" if slug else None
    country = str(merged_comic.get("country") or comic.get("country") or "").strip() or None

    ch_info = extract_chapters_summary(
        detail_payload=detail_payload,
        en_chapters_payload=en_chapters_payload,
        all_chapters_payload=all_chapters_payload,
        search_comic=comic,
    )

    # Check ambiguity / uncertainty conditions
    reasons: list[str] = []
    if best.score < matching_config.auto_accept_threshold:
        if best.score >= matching_config.high_confidence_threshold:
            reasons.append(
                f"High confidence ({best.score:.1f}%) below auto-accept threshold "
                f"({matching_config.auto_accept_threshold:.0f}%) — manual review recommended"
            )
        else:
            reasons.append(
                f"Possible fuzzy match ({best.score:.1f}%) between '{best.matched_kakao_text}' "
                f"and '{best.matched_comick_text}'"
            )

    # Flag if multiple distinct Comick entries tie near the top without deterministic KakaoID verification
    if (
        not best.kakao_id_verified
        and second is not None
        and second.score >= matching_config.possible_match_threshold
        and (best.score - second.score) <= 2.0
        and best.score < 100.0
    ):
        second_slug = str(second.comic.get("slug") or "")
        reasons.append(
            f"Multiple close Comick candidates (runner-up '{second.comic.get('title')}' "
            f"[{second_slug}] scored {second.score:.1f}%)"
        )

    if best.conflicting_kakao_ids and best.stage.startswith("stage4_"):
        reasons.append(
            f"Comick external raw link points to different KakaoPage ID(s): {', '.join(best.conflicting_kakao_ids)}"
        )

    if reasons:
        return ComickResult(
            kakao_id=title.kakao_id,
            match_status="Uncertain - Manual Verification",
            comick_status_bucket="Uncertain",
            comick_id=comick_id,
            comick_hid=hid,
            comick_slug=slug,
            comick_title=display_title,
            comick_alt_titles=all_alts,
            comick_url=comick_url,
            comick_country=country,
            match_score=best.score,
            match_stage=best.stage,
            uncertainty_reason="; ".join(reasons),
            latest_chapter=ch_info["latest_chapter"],
            chapter_count=ch_info["chapter_count"],
            en_chapter_count=ch_info["en_chapter_count"],
            translation_completed=ch_info["translation_completed"],
            available_languages=ch_info["available_languages"],
            scanlation_groups=ch_info["scanlation_groups"],
            kakao_id_verified=best.kakao_id_verified,
            verification_timestamp=now_iso,
        )

    # Classified as Found — now distinguish translation coverage (cases 1, 2, 3 from spec)
    ch_count = ch_info["chapter_count"]
    en_count = ch_info["en_chapter_count"]
    latest_ch_str = ch_info["latest_chapter"]
    tl_completed = ch_info["translation_completed"]
    langs = ch_info["available_languages"]

    has_any_chapters = bool(
        (ch_count is not None and ch_count > 0)
        or (en_count is not None and en_count > 0)
        or (latest_ch_str is not None and latest_ch_str != "")
    )

    if not has_any_chapters:
        coverage_status = "Found - No Chapters Available"
    else:
        incomplete = False
        # Case A: Preferred language (e.g. English) has 0 chapters even though other languages exist
        if preferred_language and en_count == 0 and (ch_count or 0) > 0:
            incomplete = True
        elif preferred_language and langs and preferred_language not in langs:
            incomplete = True

        # Case B: KakaoPage episode count is known and Comick latest chapter lags significantly
        if not incomplete and title.episode_count and tl_completed is not True:
            latest_num = _parse_numeric_chapter(latest_ch_str)
            if latest_num is not None:
                gap = title.episode_count - latest_num
                gap_ratio = gap / max(1, title.episode_count)
                if (
                    gap >= matching_config.incomplete_chapter_min_gap
                    and gap_ratio >= matching_config.incomplete_chapter_gap_ratio
                ):
                    incomplete = True

        coverage_status = "Found - Incomplete Coverage" if incomplete else "Found - Chapters Available"

    return ComickResult(
        kakao_id=title.kakao_id,
        match_status=coverage_status,
        comick_status_bucket="Found",
        comick_id=comick_id,
        comick_hid=hid,
        comick_slug=slug,
        comick_title=display_title,
        comick_alt_titles=all_alts,
        comick_url=comick_url,
        comick_country=country,
        match_score=best.score,
        match_stage=best.stage,
        uncertainty_reason="",
        latest_chapter=latest_ch_str,
        chapter_count=ch_count,
        en_chapter_count=en_count,
        translation_completed=tl_completed,
        available_languages=langs,
        scanlation_groups=ch_info["scanlation_groups"],
        kakao_id_verified=best.kakao_id_verified,
        verification_timestamp=now_iso,
    )
