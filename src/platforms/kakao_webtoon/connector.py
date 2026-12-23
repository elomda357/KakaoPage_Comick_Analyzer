"""Kakao Webtoon connector (official migrated Kakao Webtoon hub on KakaoPage BFF).

Live technical reality (verified 2026-12-23):
- Standalone Kakao Webtoon (`webtoon.kakao.com` / `gateway-kw.kakao.com`) officially terminated
  on November 9, 2026 (`HTTP 510 SERVICE_TERMINATED / LIBRARY_MODE_NOT_ALLOWED`) when Kakao Entertainment
  merged its ~16,000 webtoons into KakaoPage's `카카오웹툰` channel (`screen_uid=188` / `187`).
- This connector probes legacy `gateway-kw.kakao.com` honestly to record its status, and dynamically
  discovers and crawls all live Kakao Webtoon collections (`landing/series/poster`) hosted on
  `bff-page.kakao.com`, preserving exact integer `kakao_webtoon_views`.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Optional
from urllib.parse import parse_qs, unquote, urlparse

import httpx

from src.core.config import AppConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.core.rate_limiter import AsyncRateLimiter
from src.database.database import AnalyzerDatabase
from src.database.models import (
    CategoryIntegrityReport,
    METRIC_KAKAO_WEBTOON_VIEWS,
    METRIC_UNAVAILABLE,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformCrawlState,
    PlatformTitle,
)
from src.kakao.popularity import parse_view_count
from src.platforms.base import PlatformConnector, PlatformCrawlOutcome
from src.utils.normalization import clean_whitespace
from src.utils.retry import RecoverableRequestError, classify_http_status, retry_async

logger = get_logger("platforms.kakao_webtoon")

BFF_BASE = "https://bff-page.kakao.com"
LEGACY_GW_PROBE = "https://gateway-kw.kakao.com/section/v2/timetables/days?placement=timetable_mon"
BFF_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://page.kakao.com/",
    "Origin": "https://page.kakao.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
}


class KakaoWebtoonConnector(PlatformConnector):
    """Independent Kakao Webtoon connector supporting the officially migrated Kakao Webtoon hub."""

    platform_id = "kakao_webtoon"
    display_name = "Kakao Webtoon (카카오웹툰 — Migrated Hub)"
    report_filename = "kakao_webtoon_titles.csv"
    default_popularity_metric_type = METRIC_KAKAO_WEBTOON_VIEWS
    authentication_requirement = "None (public migrated hub endpoints on bff-page.kakao.com)"

    def __init__(
        self,
        config: AppConfig,
        db: AnalyzerDatabase,
        *,
        progress: Optional[ProgressDisplay] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        super().__init__(config, db, progress=progress)
        self._transport = transport
        rc = self.runtime_config
        self.rate_limiter = AsyncRateLimiter(rc.requests_per_second, rc.burst_size)

    def _make_client(self) -> httpx.AsyncClient:
        rc = self.runtime_config
        return httpx.AsyncClient(
            base_url=BFF_BASE,
            headers=BFF_HEADERS,
            timeout=httpx.Timeout(rc.timeout_seconds),
            follow_redirects=True,
            transport=self._transport,
        )

    async def _get_json(
        self,
        client: httpx.AsyncClient,
        path: str,
        *,
        params: Optional[dict[str, Any]] = None,
        context: str = "kakao_webtoon",
    ) -> dict[str, Any]:
        rc = self.runtime_config

        async def _attempt() -> dict[str, Any]:
            await self.rate_limiter.acquire()
            resp = await client.get(path, params=params)
            if resp.status_code == 429:
                await self.rate_limiter.pause_for(5.0)
            err = classify_http_status(resp.status_code, str(resp.url), resp.headers.get("Retry-After"))
            if err is not None:
                if self.progress:
                    self.progress.metrics.failed_requests += 1
                raise err
            try:
                data = resp.json()
            except Exception as exc:
                raise RecoverableRequestError(f"Invalid JSON from Kakao Webtoon hub: {exc}") from exc
            if self.progress:
                self.progress.metrics.requests_completed += 1
            return data if isinstance(data, dict) else {}

        return await retry_async(
            _attempt,
            max_retries=rc.max_retries,
            backoff_base=rc.retry_backoff_base,
            backoff_max=rc.retry_backoff_max,
            context=context,
        )

    def _limitations(self) -> list[str]:
        return [
            "Standalone webtoon.kakao.com / gateway-kw.kakao.com terminated on 2026-11-09 "
            "(HTTP 510 SERVICE_TERMINATED / LIBRARY_MODE_NOT_ALLOWED) and merged into KakaoPage's '카카오웹툰' hub.",
            "This connector dynamically discovers and crawls live Kakao Webtoon collections via KakaoPage's official "
            "카카오웹툰 hub (screen_uid=188/187/46 landing collections). For the full merged 22,690+ webtoon catalog, "
            "enable kakao_page alongside kakao_webtoon.",
        ]

    @staticmethod
    def _extract_landing_reference(scheme: Optional[str]) -> Optional[str]:
        if not scheme or "landing/series/poster" not in scheme:
            return None
        parsed = urlparse(scheme)
        qs = parse_qs(parsed.query)
        ref = qs.get("reference")
        if ref and ref[0]:
            return unquote(ref[0])
        return None

    async def _probe_legacy_status(self, client: httpx.AsyncClient) -> str:
        if self._transport is not None:
            return "legacy_skipped_in_mock"
        try:
            resp = await client.get(
                LEGACY_GW_PROBE,
                headers={"Referer": "https://webtoon.kakao.com/", "Origin": "https://webtoon.kakao.com"},
            )
            if resp.status_code == 510 or "SERVICE_TERMINATED" in resp.text:
                return "terminated_510"
            return f"http_{resp.status_code}"
        except Exception as exc:
            return f"unreachable:{exc}"

    async def check_availability(self) -> PlatformAvailabilityReport:
        avail = self.base_availability()
        avail.technical_limitations.extend(self._limitations())
        try:
            async with self._make_client() as client:
                legacy = await self._probe_legacy_status(client)
                data = await self._get_json(
                    client, "/api/gateway/view/v1/layout", params={"screen_uid": 188}, context="kakao_webtoon.health"
                )
            if isinstance((data.get("result") or {}).get("layout"), list):
                avail.accessible = True
                avail.category_discovery_available = True
                avail.pagination_supported = True
                avail.title_extraction_available = True
                avail.popularity_extraction_available = True
                avail.status = "degraded" if legacy == "terminated_510" else "ok"
            else:
                avail.status = "unavailable"
        except Exception as exc:
            avail.accessible = False
            avail.status = "unavailable"
            avail.errors.append(str(exc))
        return avail

    async def discover_categories(self) -> tuple[list[PlatformCategory], PlatformAvailabilityReport]:
        avail = self.base_availability()
        avail.technical_limitations.extend(self._limitations())
        categories: list[PlatformCategory] = []
        seen_refs: set[str] = set()

        try:
            async with self._make_client() as client:
                # 1. Dynamically discover Kakao Webtoon screen UIDs from subtab/list
                subtab = await self._get_json(client, "/api/gateway/view/v2/subtab/list", context="kakao_webtoon.subtabs")
                kw_screen_uids: list[int] = []
                for menu in (subtab.get("result") or {}).get("menu") or []:
                    for scr in menu.get("screen_list") or []:
                        title_ko = str(scr.get("title") or "")
                        tp_en = str(((scr.get("translate_property") or {}).get("title") or {}).get("en") or "")
                        if "카카오웹툰" in title_ko or "KAKAO WEBTOON" in tp_en.upper():
                            uid = scr.get("uid")
                            if isinstance(uid, int) and uid not in kw_screen_uids:
                                kw_screen_uids.append(uid)

                # Always also inspect screen 46 (Home) for explicitly titled 카카오웹툰 collections
                probe_screens = list(dict.fromkeys(kw_screen_uids + [46]))

                for scr_uid in probe_screens:
                    layout_data = await self._get_json(
                        client,
                        "/api/gateway/view/v1/layout",
                        params={"screen_uid": scr_uid},
                        context=f"kakao_webtoon.layout[{scr_uid}]",
                    )
                    res = layout_data.get("result") or {}
                    ref_cards = (res.get("reference") or {}).get("series_card_view") or {}

                    for sec in res.get("layout") or []:
                        sec_title = clean_whitespace(str(sec.get("title") or ""))
                        scheme = sec.get("scheme")
                        landing_ref = self._extract_landing_reference(scheme)

                        # On Home screen (46), include ONLY sections explicitly belonging to 카카오웹툰
                        if scr_uid == 46 and "카카오웹툰" not in sec_title:
                            continue

                        if landing_ref and landing_ref not in seen_refs:
                            seen_refs.add(landing_ref)
                            # Probe page 0 to get real total_count dynamically
                            p0 = await self._get_json(
                                client,
                                "/api/gateway/view/v1/landing/series/poster",
                                params={"reference": landing_ref, "page": 0},
                                context=f"kakao_webtoon.probe[{landing_ref}]",
                            )
                            p0_res = p0.get("result") or {}
                            tot = p0_res.get("total_count")
                            label = sec_title or str(p0_res.get("title") or landing_ref)
                            categories.append(
                                PlatformCategory(
                                    platform=self.platform_id,
                                    category_id=f"landing:{landing_ref}",
                                    category_name=f"카카오웹툰 - {label}",
                                    category_name_en=f"Kakao Webtoon - {label}",
                                    parent_category_id=None,
                                    total_count_estimate=int(tot) if isinstance(tot, int) else len(p0_res.get("list") or []),
                                    is_root=False,
                                    metadata={"kind": "landing", "reference": landing_ref, "screen_uid": scr_uid},
                                )
                            )
                        elif scr_uid != 46 and sec_title:
                            vdata = sec.get("view_data") or {}
                            vref = vdata.get("reference_key")
                            if vref and vref in ref_cards and vref not in seen_refs:
                                seen_refs.add(vref)
                                categories.append(
                                    PlatformCategory(
                                        platform=self.platform_id,
                                        category_id=f"section:{scr_uid}:{sec.get('uid')}",
                                        category_name=f"카카오웹툰 - {sec_title}",
                                        category_name_en=f"Kakao Webtoon - {sec_title}",
                                        parent_category_id=None,
                                        total_count_estimate=len(ref_cards.get(vref) or []),
                                        is_root=False,
                                        metadata={"kind": "inline_section", "screen_uid": scr_uid, "reference_key": vref},
                                    )
                                )

            await self.db.upsert_platform_categories(categories)
            avail.accessible = True
            avail.category_discovery_available = bool(categories)
            avail.pagination_supported = True
            avail.title_extraction_available = True
            avail.popularity_extraction_available = True
            avail.categories_discovered = len(categories)
            avail.status = "degraded"  # Honest note: migrated hub (standalone terminated 2026-11-09)
            return categories, avail
        except Exception as exc:
            logger.error(f"Kakao Webtoon category discovery failed: {exc}")
            avail.accessible = False
            avail.status = "failed"
            avail.errors.append(str(exc))
            return [], avail

    def _parse_series_item(self, item: dict[str, Any], *, category: PlatformCategory) -> Optional[PlatformTitle]:
        sid = item.get("series_id") or item.get("id")
        title = clean_whitespace(str(item.get("title") or ""))
        if sid is None or not title:
            return None
        sid_str = str(sid)
        sp = item.get("service_property") or {}
        vc_raw, vc_int = parse_view_count(sp.get("view_count") if isinstance(sp, dict) else None)
        on_issue = item.get("on_issue")
        is_completed = True if (isinstance(on_issue, str) and on_issue.upper() == "N") else (
            False if (isinstance(on_issue, str) and on_issue.upper() == "Y") else None
        )
        return PlatformTitle(
            platform=self.platform_id,
            platform_title_id=sid_str,
            korean_title=title,
            title_url=f"https://page.kakao.com/content/{sid_str}",
            category_id=category.category_id,
            category_name=category.category_name,
            category_name_en=category.category_name_en,
            authors=clean_whitespace(str(item.get("authors") or "")),
            popularity_raw=vc_raw,
            popularity_numeric=float(vc_int) if vc_int is not None else None,
            popularity_metric_type=METRIC_KAKAO_WEBTOON_VIEWS if vc_int is not None else METRIC_UNAVAILABLE,
            popularity_display=vc_raw,
            is_completed=is_completed,
            age_grade=item.get("age_grade") if isinstance(item.get("age_grade"), int) else None,
            discovery_timestamp=datetime.now(timezone.utc).isoformat(),
            platform_metadata={
                "source_hub": "bff-page.kakao.com (migrated from webtoon.kakao.com)",
                "sub_category": item.get("sub_category"),
            },
            category_ids=[category.category_id],
            category_labels=[category.category_name],
        )

    async def crawl_categories(
        self,
        selected_categories: list[PlatformCategory],
        *,
        all_categories: list[PlatformCategory],
        excluded_category_ids: list[str],
        execution_id: str,
        resume: bool = True,
        refresh_existing: bool = True,
    ) -> PlatformCrawlOutcome:
        avail = self.base_availability()
        avail.categories_discovered = len(all_categories)
        avail.categories_selected = len(selected_categories)
        avail.technical_limitations.extend(self._limitations())
        if not selected_categories:
            avail.status = "skipped"
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail)

        rc = self.runtime_config
        reports: list[CategoryIntegrityReport] = []
        seen_ids: set[str] = set()

        try:
            async with self._make_client() as client:
                for cat in selected_categories:
                    rep = CategoryIntegrityReport(
                        platform=self.platform_id,
                        category_id=cat.category_id,
                        category_name=cat.category_name,
                        expected_total=cat.total_count_estimate,
                    )
                    state = (
                        await self.db.get_platform_crawl_state(execution_id, self.platform_id, cat.category_id)
                        if resume
                        else None
                    )
                    if state and state.status == "completed":
                        rep.pages_processed = max(0, state.last_completed_page + 1)
                        rep.pages_discovered = state.total_pages_discovered or rep.pages_processed
                        rep.unique_titles_collected = state.items_collected
                        reports.append(rep)
                        continue

                    meta = cat.metadata or {}
                    kind = meta.get("kind") or "landing"

                    if kind == "inline_section":
                        scr_uid = meta.get("screen_uid", 188)
                        ref_key = meta.get("reference_key", "")
                        data = await self._get_json(
                            client, "/api/gateway/view/v1/layout", params={"screen_uid": scr_uid}, context=f"kakao_webtoon.sec[{ref_key}]"
                        )
                        items = (((data.get("result") or {}).get("reference") or {}).get("series_card_view") or {}).get(ref_key) or []
                        parsed = [pt for x in items if (pt := self._parse_series_item(x, category=cat)) is not None]
                        for pt in parsed:
                            rep.raw_items_seen += 1
                            if pt.platform_title_id in seen_ids:
                                rep.duplicates_skipped += 1
                            else:
                                seen_ids.add(pt.platform_title_id)
                                rep.unique_titles_collected += 1
                        if parsed:
                            await self.db.upsert_platform_titles(parsed, execution_id=execution_id, refresh_existing=refresh_existing)
                        rep.pages_discovered = 1
                        rep.pages_processed = 1
                        await self.db.upsert_platform_crawl_state(
                            PlatformCrawlState(
                                execution_id=execution_id,
                                platform=self.platform_id,
                                category_id=cat.category_id,
                                current_page=1,
                                last_completed_page=0,
                                total_pages_discovered=1,
                                expected_total_items=len(parsed),
                                items_collected=rep.unique_titles_collected,
                                status="completed",
                            )
                        )
                        reports.append(rep)
                        continue

                    # Paginated landing/series/poster (0-indexed!)
                    landing_ref = meta.get("reference") or cat.category_id.split("landing:", 1)[-1]
                    page = (state.last_completed_page + 1) if (state and state.last_completed_page >= 0) else 0
                    while True:
                        if rc.max_pages_per_category is not None and page >= rc.max_pages_per_category:
                            break
                        try:
                            data = await self._get_json(
                                client,
                                "/api/gateway/view/v1/landing/series/poster",
                                params={"reference": landing_ref, "page": page},
                                context=f"kakao_webtoon.landing[{landing_ref} p={page}]",
                            )
                        except Exception as exc:
                            rep.failed_pages.append(page)
                            rep.warnings.append(f"Page {page} failed: {exc}")
                            break

                        res = data.get("result") or {}
                        items = res.get("list") or []
                        if page == 0 and isinstance(res.get("total_count"), int):
                            rep.expected_total = res["total_count"]
                            psize = max(1, len(items) or 25)
                            exp_pages = math.ceil(rep.expected_total / psize)
                            rep.pages_discovered = (
                                min(exp_pages, rc.max_pages_per_category) if rc.max_pages_per_category else exp_pages
                            )

                        if not items:
                            break
                        parsed = [pt for x in items if (pt := self._parse_series_item(x, category=cat)) is not None]
                        for pt in parsed:
                            rep.raw_items_seen += 1
                            if pt.platform_title_id in seen_ids:
                                rep.duplicates_skipped += 1
                            else:
                                seen_ids.add(pt.platform_title_id)
                                rep.unique_titles_collected += 1

                        if parsed:
                            await self.db.upsert_platform_titles(parsed, execution_id=execution_id, refresh_existing=refresh_existing)
                        rep.pages_processed += 1
                        if self.progress:
                            self.progress.metrics.pages_processed += 1
                            self.progress.metrics.titles_discovered += len(parsed)
                            self.progress.refresh()

                        await self.db.upsert_platform_crawl_state(
                            PlatformCrawlState(
                                execution_id=execution_id,
                                platform=self.platform_id,
                                category_id=cat.category_id,
                                current_page=page + 1,
                                last_completed_page=page,
                                total_pages_discovered=rep.pages_discovered or (page + 1),
                                expected_total_items=rep.expected_total,
                                items_collected=rep.unique_titles_collected,
                                status="running",
                            )
                        )
                        if bool(res.get("is_end")):
                            break
                        page += 1

                    rep.status = "completed" if not rep.failed_pages else "completed_with_errors"
                    await self.db.upsert_platform_crawl_state(
                        PlatformCrawlState(
                            execution_id=execution_id,
                            platform=self.platform_id,
                            category_id=cat.category_id,
                            current_page=page + 1,
                            last_completed_page=max(0, page),
                            total_pages_discovered=rep.pages_discovered or rep.pages_processed,
                            expected_total_items=rep.expected_total,
                            items_collected=rep.unique_titles_collected,
                            status=rep.status,
                        )
                    )
                    reports.append(rep)

            stored = await self.db.get_platform_titles_for_execution(execution_id, platform=self.platform_id)
            avail.accessible = True
            avail.category_discovery_available = True
            avail.pagination_supported = True
            avail.title_extraction_available = True
            avail.popularity_extraction_available = True
            avail.titles_discovered = len(stored)
            avail.pages_processed = sum(r.pages_processed for r in reports)
            avail.failed_pages = sum(len(r.failed_pages) for r in reports)
            avail.status = "degraded"  # Honest migrated-hub status
            return PlatformCrawlOutcome(
                platform=self.platform_id,
                availability=avail,
                titles=stored,
                category_integrity=reports,
            )
        except Exception as exc:
            logger.error(f"Kakao Webtoon crawl failed: {exc}")
            avail.status = "failed"
            avail.errors.append(str(exc))
            return PlatformCrawlOutcome(platform=self.platform_id, availability=avail, category_integrity=reports)
