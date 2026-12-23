"""Parallel Comick.dev search, caching, detail verification, and batch persistence."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any, Optional

from src.comick.client import ComickClient
from src.comick.matching import (
    CandidateMatch,
    apply_detail_verification,
    classify_match,
    score_candidate,
)
from src.core.config import AppConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.database.models import ComickResult, KakaoTitle, PlatformTitle
from src.utils.normalization import (
    build_search_queries,
    clean_whitespace,
    normalize_without_edition,
    strip_edition_tags,
)

logger = get_logger("comick.search")


class ComickComparator:
    """Compares discovered KakaoPage titles against Comick.dev with caching and controlled concurrency."""

    def __init__(
        self,
        config: AppConfig,
        db: AnalyzerDatabase,
        *,
        progress: Optional[ProgressDisplay] = None,
        client: Optional[ComickClient] = None,
    ) -> None:
        self.config = config
        self.db = db
        self.progress = progress
        self._external_client = client
        # In-memory query cache within a single execution run avoids duplicate identical searches
        self._query_cache: dict[str, list[dict[str, Any]]] = {}
        self._detail_cache: dict[str, Optional[dict[str, Any]]] = {}
        self._chapters_cache: dict[tuple[str, Optional[str]], Optional[dict[str, Any]]] = {}
        self.detail_enrichment_restricted: bool = False

    async def compare_titles(
        self,
        titles: list[KakaoTitle],
        *,
        refresh: Optional[bool] = None,
        compare_new_only: Optional[bool] = None,
    ) -> dict[str, ComickResult]:
        """Compare a list of KakaoPage titles against Comick.dev, persisting results incrementally."""
        if not titles:
            return {}

        do_refresh = self.config.execution.refresh_comick if refresh is None else refresh
        only_new = self.config.execution.compare_new_only if compare_new_only is None else compare_new_only

        kakao_ids = [t.kakao_id for t in titles]
        cached_map: dict[str, ComickResult] = {}
        if not do_refresh:
            ttl = None if only_new else self.config.comick.cache_ttl_days
            cached_map = await self.db.get_comick_results_map(
                kakao_ids,
                max_age_days=ttl,
                exclude_errors=True,
            )

        pending_titles = [t for t in titles if t.kakao_id not in cached_map]
        logger.info(
            f"Comick comparison plan: {len(titles)} total titles, {len(cached_map)} cached, "
            f"{len(pending_titles)} to query",
            extra={
                "structured": {
                    "total": len(titles),
                    "cached": len(cached_map),
                    "pending": len(pending_titles),
                }
            },
        )

        if self.progress:
            self.progress.metrics.set_phase("Comparing Titles Against Comick.dev")
            self.progress.metrics.titles_awaiting_comick = len(titles)
            self.progress.metrics.titles_comick_processed = len(cached_map)
            for res in cached_map.values():
                self._tally_progress(res)
            self.progress.refresh(force=True)

        if not pending_titles:
            return cached_map

        if self._external_client is not None:
            new_results = await self._run_batch(self._external_client, pending_titles)
            self.detail_enrichment_restricted = self._external_client.detail_endpoints_blocked
        else:
            async with ComickClient(self.config.comick, progress=self.progress) as client:
                new_results = await self._run_batch(client, pending_titles)
                self.detail_enrichment_restricted = client.detail_endpoints_blocked

        merged = dict(cached_map)
        merged.update(new_results)
        return merged

    async def compare_platform_titles(
        self,
        platform_titles: list[PlatformTitle],
        *,
        refresh: Optional[bool] = None,
        compare_new_only: Optional[bool] = None,
    ) -> dict[str, ComickResult]:
        """Compare multi-platform titles against Comick.dev with work-level & normalized-title deduplication.

        Returns a dict keyed by `PlatformTitle.global_key` (`'platform:title_id'`).
        Works appearing across multiple platforms (same `work_id` or same normalized Korean title)
        are queried ONCE against Comick.dev and reused across every platform listing.
        """
        if not platform_titles:
            return {}

        do_refresh = self.config.execution.refresh_comick if refresh is None else refresh
        only_new = self.config.execution.compare_new_only if compare_new_only is None else compare_new_only
        ttl = None if only_new else self.config.comick.cache_ttl_days

        # 1. Group listings by unified work_id (or normalized Korean title) to pick ONE representative query per work
        rep_by_group: dict[str, PlatformTitle] = {}
        group_members: dict[str, list[PlatformTitle]] = {}

        for pt in platform_titles:
            norm_key = normalize_without_edition(pt.korean_title) or pt.global_key
            group_key = pt.work_id or f"norm:{norm_key}"
            group_members.setdefault(group_key, []).append(pt)
            # Prefer a KakaoPage listing (for KakaoID link verification) and cleaner canonical titles
            # without edition tags like [스크롤] / [완결] as the representative query.
            def _rep_rank(item: PlatformTitle) -> tuple[int, int, int]:
                is_kakao = 1 if item.platform == "kakao_page" else 0
                is_clean = 1 if strip_edition_tags(item.korean_title) == clean_whitespace(item.korean_title) else 0
                return (is_kakao, is_clean, -len(item.korean_title))

            if group_key not in rep_by_group or _rep_rank(pt) > _rep_rank(rep_by_group[group_key]):
                rep_by_group[group_key] = pt

        # 2. Check existing SQLite cache (both comick_results by ID/global_key AND comick_title_cache by normalized title!)
        norm_keys = [
            normalize_without_edition(rep.korean_title)
            for rep in rep_by_group.values()
            if normalize_without_edition(rep.korean_title)
        ]
        all_listing_keys: list[str] = []
        for pt in platform_titles:
            all_listing_keys.append(pt.global_key)
            if pt.platform == "kakao_page":
                all_listing_keys.append(pt.platform_title_id)

        id_cache: dict[str, ComickResult] = {}
        title_cache: dict[str, ComickResult] = {}
        if not do_refresh:
            id_cache = await self.db.get_comick_results_map(all_listing_keys, max_age_days=ttl, exclude_errors=True)
            title_cache = await self.db.get_comick_title_cache_map(norm_keys, max_age_days=ttl)

        resolved_by_group: dict[str, ComickResult] = {}
        pending_groups: list[tuple[str, PlatformTitle, KakaoTitle]] = []

        for gkey, rep in rep_by_group.items():
            # Merge distinct alternative titles across all platforms sharing this work for higher Comick recall,
            # while avoiding redundant edition-tag variants that normalize identically to the primary title.
            merged_alts: list[str] = []
            seen_norms: set[str] = set()
            rep_norm = normalize_without_edition(rep.korean_title)
            if rep_norm:
                seen_norms.add(rep_norm)
            for member in group_members[gkey]:
                for cand in [member.korean_title, *member.alternative_titles]:
                    if not cand:
                        continue
                    cn = normalize_without_edition(cand)
                    if cn and cn not in seen_norms:
                        seen_norms.add(cn)
                        merged_alts.append(cand)

            cached: Optional[ComickResult] = None
            if not do_refresh:
                for member in group_members[gkey]:
                    lookup_id = member.platform_title_id if member.platform == "kakao_page" else member.global_key
                    if lookup_id in id_cache:
                        cached = id_cache[lookup_id]
                        break
                    if member.global_key in id_cache:
                        cached = id_cache[member.global_key]
                        break
                if cached is None:
                    nk = normalize_without_edition(rep.korean_title)
                    if nk in title_cache:
                        cached = title_cache[nk]

            if cached is not None:
                resolved_by_group[gkey] = cached
            else:
                adapted = rep.to_kakao_title()
                # If another platform in this unified work provides the exact untagged canonical title,
                # prefer searching that clean title first instead of an edition-tagged variant.
                rep_stripped = strip_edition_tags(adapted.korean_title)
                if rep_stripped != clean_whitespace(adapted.korean_title):
                    for member in group_members[gkey]:
                        if clean_whitespace(member.korean_title) == rep_stripped:
                            adapted.korean_title = rep_stripped
                            break
                adapted.alternative_titles = merged_alts
                pending_groups.append((gkey, rep, adapted))

        logger.info(
            f"Multi-platform Comick plan: {len(platform_titles)} total listings -> "
            f"{len(rep_by_group)} unique works ({len(resolved_by_group)} cached, {len(pending_groups)} to query)",
            extra={
                "structured": {
                    "total_listings": len(platform_titles),
                    "unique_works": len(rep_by_group),
                    "cached_works": len(resolved_by_group),
                    "pending_works": len(pending_groups),
                }
            },
        )

        if self.progress:
            self.progress.metrics.set_phase("Comparing Unique Works Against Comick.dev")
            self.progress.metrics.titles_awaiting_comick = len(rep_by_group)
            self.progress.metrics.titles_comick_processed = len(resolved_by_group)
            for res in resolved_by_group.values():
                self._tally_progress(res)
            self.progress.refresh(force=True)

        if pending_groups:
            pending_adapted = [item[2] for item in pending_groups]
            if self._external_client is not None:
                raw_new = await self._run_batch(self._external_client, pending_adapted)
                self.detail_enrichment_restricted = self._external_client.detail_endpoints_blocked
            else:
                async with ComickClient(self.config.comick, progress=self.progress) as client:
                    raw_new = await self._run_batch(client, pending_adapted)
                    self.detail_enrichment_restricted = client.detail_endpoints_blocked

            cache_updates: dict[str, ComickResult] = {}
            for gkey, rep, adapted in pending_groups:
                res = raw_new.get(adapted.kakao_id)
                if res is not None:
                    resolved_by_group[gkey] = res
                    for member in group_members[gkey]:
                        nk = normalize_without_edition(member.korean_title)
                        if nk:
                            cache_updates[nk] = res
            if cache_updates:
                await self.db.upsert_comick_title_cache(cache_updates)

        # 3. Project each work's Comick result cleanly onto every platform listing (preserving source platform!)
        final_map: dict[str, ComickResult] = {}
        listing_rows_to_persist: list[ComickResult] = []
        for gkey, members in group_members.items():
            base = resolved_by_group.get(gkey)
            if base is None:
                continue
            for pt in members:
                projected = ComickResult(
                    kakao_id=pt.global_key,
                    match_status=base.match_status,
                    comick_status_bucket=base.comick_status_bucket,
                    comick_id=base.comick_id,
                    comick_hid=base.comick_hid,
                    comick_slug=base.comick_slug,
                    comick_title=base.comick_title,
                    comick_alt_titles=list(base.comick_alt_titles),
                    comick_url=base.comick_url,
                    comick_country=base.comick_country,
                    match_score=base.match_score,
                    match_stage=base.match_stage,
                    uncertainty_reason=base.uncertainty_reason,
                    latest_chapter=base.latest_chapter,
                    chapter_count=base.chapter_count,
                    en_chapter_count=base.en_chapter_count,
                    translation_completed=base.translation_completed,
                    available_languages=list(base.available_languages),
                    scanlation_groups=list(base.scanlation_groups),
                    kakao_id_verified=base.kakao_id_verified,
                    verification_timestamp=base.verification_timestamp,
                    raw_error=base.raw_error,
                    source_platform=pt.platform,
                    source_title=pt.korean_title,
                    work_id=pt.work_id,
                )
                final_map[pt.global_key] = projected
                listing_rows_to_persist.append(projected)

        if listing_rows_to_persist:
            await self.db.upsert_comick_results(listing_rows_to_persist)

        return final_map

    def _tally_progress(self, res: ComickResult) -> None:
        if not self.progress:
            return
        if res.comick_status_bucket == "Found":
            self.progress.metrics.titles_matched += 1
        elif res.comick_status_bucket == "Not Found":
            self.progress.metrics.titles_not_found += 1
        elif res.comick_status_bucket == "Uncertain":
            self.progress.metrics.titles_uncertain += 1

    async def _cached_search(
        self,
        client: ComickClient,
        sem: asyncio.Semaphore,
        query: str,
    ) -> list[dict[str, Any]]:
        if query in self._query_cache:
            return self._query_cache[query]
        async with sem:
            if query in self._query_cache:
                return self._query_cache[query]
            hits = await client.search_comics(query, limit=self.config.comick.search_limit)
            self._query_cache[query] = hits
            return hits

    async def _cached_detail(
        self,
        client: ComickClient,
        sem: asyncio.Semaphore,
        slug: str,
    ) -> Optional[dict[str, Any]]:
        if slug in self._detail_cache:
            return self._detail_cache[slug]
        async with sem:
            if slug in self._detail_cache:
                return self._detail_cache[slug]
            detail = await client.get_comic_detail(slug)
            self._detail_cache[slug] = detail
            return detail

    async def _cached_chapters(
        self,
        client: ComickClient,
        sem: asyncio.Semaphore,
        hid: str,
        lang: Optional[str],
    ) -> Optional[dict[str, Any]]:
        key = (hid, lang)
        if key in self._chapters_cache:
            return self._chapters_cache[key]
        async with sem:
            if key in self._chapters_cache:
                return self._chapters_cache[key]
            chapters = await client.get_comic_chapters(hid, lang=lang, limit=20)
            self._chapters_cache[key] = chapters
            return chapters

    async def _evaluate_single_title(
        self,
        client: ComickClient,
        search_sem: asyncio.Semaphore,
        detail_sem: asyncio.Semaphore,
        title: KakaoTitle,
    ) -> ComickResult:
        queries = build_search_queries(title.korean_title, title.alternative_titles)
        candidates_by_key: dict[str, dict[str, Any]] = {}
        best_preliminary_score = 0.0

        try:
            for q in queries:
                hits = await self._cached_search(client, search_sem, q)
                for comic in hits:
                    key = str(comic.get("hid") or comic.get("slug") or comic.get("id") or "")
                    if not key:
                        continue
                    if key not in candidates_by_key:
                        candidates_by_key[key] = comic
                        scored = score_candidate(title, comic)
                        if scored.score > best_preliminary_score:
                            best_preliminary_score = scored.score
                # Early exit on exact / very high match to avoid redundant queries
                if best_preliminary_score >= self.config.matching.very_high_confidence_threshold:
                    break

            ranked: list[CandidateMatch] = [
                score_candidate(title, c) for c in candidates_by_key.values()
            ]
            ranked.sort(
                key=lambda c: (
                    c.score,
                    1 if (c.comic.get("last_chapter") is not None) else 0,
                    int(c.comic.get("user_follow_count") or 0),
                ),
                reverse=True,
            )

            detail_payload: Optional[dict[str, Any]] = None
            en_chapters_payload: Optional[dict[str, Any]] = None
            all_chapters_payload: Optional[dict[str, Any]] = None

            if (
                ranked
                and ranked[0].score >= self.config.matching.possible_match_threshold
                and self.config.matching.verify_top_candidates_via_detail
                and not client.detail_endpoints_blocked
            ):
                # Optional detail enrichment: inspect top candidate(s) when detail endpoint is open
                inspect_count = 2 if (len(ranked) > 1 and (ranked[0].score - ranked[1].score) <= 5.0) else 1
                detail_map: dict[int, Optional[dict[str, Any]]] = {}
                for idx in range(inspect_count):
                    if client.detail_endpoints_blocked:
                        break
                    slug = str(ranked[idx].comic.get("slug") or "")
                    if slug:
                        try:
                            det = await self._cached_detail(client, detail_sem, slug)
                        except Exception as det_exc:
                            logger.warning(f"Optional Comick detail lookup failed for {slug}: {det_exc}")
                            det = None
                        detail_map[idx] = det
                        apply_detail_verification(ranked[idx], title, det)

                # Re-sort in case candidate #2 matched kakao_id directly!
                ranked_with_idx = list(enumerate(ranked))
                ranked_with_idx.sort(
                    key=lambda pair: (
                        pair[1].kakao_id_verified,
                        pair[1].score,
                        1 if (pair[1].comic.get("last_chapter") is not None) else 0,
                    ),
                    reverse=True,
                )
                top_orig_idx, top_cand = ranked_with_idx[0]
                ranked = [pair[1] for pair in ranked_with_idx]
                detail_payload = detail_map.get(top_orig_idx)

                hid = str(
                    ((detail_payload or {}).get("comic") or {}).get("hid")
                    or top_cand.comic.get("hid")
                    or ""
                )
                if hid and not client.detail_endpoints_blocked:
                    pref_lang = self.config.comick.preferred_language
                    try:
                        if pref_lang:
                            en_chapters_payload = await self._cached_chapters(
                                client, detail_sem, hid, pref_lang
                            )
                        if (not en_chapters_payload or not en_chapters_payload.get("chapters")) and not client.detail_endpoints_blocked:
                            all_chapters_payload = await self._cached_chapters(client, detail_sem, hid, None)
                    except Exception as ch_exc:
                        logger.warning(f"Optional Comick chapters lookup failed for hid={hid}: {ch_exc}")

            return classify_match(
                title,
                ranked,
                matching_config=self.config.matching,
                web_base_url=self.config.comick.web_base_url,
                preferred_language=self.config.comick.preferred_language,
                detail_payload=detail_payload,
                en_chapters_payload=en_chapters_payload,
                all_chapters_payload=all_chapters_payload,
            )

        except Exception as exc:
            logger.error(
                f"Comick comparison failed for kakao_id={title.kakao_id} ({title.korean_title}): {exc}",
                extra={"structured": {"kakao_id": title.kakao_id, "error": str(exc)}},
            )
            return ComickResult(
                kakao_id=title.kakao_id,
                match_status="Error - Search Failed",
                comick_status_bucket="Error",
                match_score=0.0,
                match_stage="error",
                verification_timestamp=datetime.now(timezone.utc).isoformat(),
                raw_error=str(exc),
            )

    async def _run_batch(
        self,
        client: ComickClient,
        pending_titles: list[KakaoTitle],
    ) -> dict[str, ComickResult]:
        search_sem = asyncio.Semaphore(max(1, self.config.comick.search_concurrency))
        detail_sem = asyncio.Semaphore(max(1, self.config.comick.detail_concurrency))
        results: dict[str, ComickResult] = {}

        # Process in checkpointed chunks so interruptions never lose completed work
        chunk_size = max(10, self.config.comick.search_concurrency * 5)
        for i in range(0, len(pending_titles), chunk_size):
            chunk = pending_titles[i : i + chunk_size]
            batch_res = await asyncio.gather(
                *(self._evaluate_single_title(client, search_sem, detail_sem, t) for t in chunk)
            )
            await self.db.upsert_comick_results(batch_res)
            for res in batch_res:
                results[res.kakao_id] = res
                if self.progress:
                    self.progress.metrics.titles_comick_processed += 1
                    self._tally_progress(res)
            if self.progress:
                self.progress.refresh()

        return results
