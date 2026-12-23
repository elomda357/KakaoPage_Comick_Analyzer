"""Abstract base connector, platform capability metadata, and platform-scoped category selection."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Iterable, Optional

from src.core.config import AppConfig, PlatformRuntimeConfig
from src.core.logger import get_logger
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.database.models import (
    CategoryIntegrityReport,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformTitle,
)

logger = get_logger("platforms.base")


@dataclass
class PlatformCrawlOutcome:
    """Result returned by a single platform connector after crawling its selected categories."""

    platform: str
    availability: PlatformAvailabilityReport
    titles: list[PlatformTitle] = field(default_factory=list)
    category_integrity: list[CategoryIntegrityReport] = field(default_factory=list)


class PlatformConnector(ABC):
    """Extensible interface every Korean content platform connector must implement.

    Adding a new platform to the system requires ONLY implementing this class and
    registering it in `PlatformRegistry` — no core pipeline rewrite needed.
    """

    platform_id: str = ""
    display_name: str = ""
    report_filename: str = ""  # e.g. 'kakao_titles.csv', 'naver_webtoon_titles.csv'
    default_popularity_metric_type: str = "unavailable"
    authentication_requirement: str = "None (public endpoints)"

    def __init__(
        self,
        config: AppConfig,
        db: AnalyzerDatabase,
        *,
        progress: Optional[ProgressDisplay] = None,
    ) -> None:
        self.config = config
        self.db = db
        self.progress = progress

    @property
    def runtime_config(self) -> PlatformRuntimeConfig:
        return self.config.get_platform_config(self.platform_id)

    def base_availability(self) -> PlatformAvailabilityReport:
        return PlatformAvailabilityReport(
            platform=self.platform_id,
            display_name=self.display_name or self.runtime_config.display_name or self.platform_id,
            enabled=self.runtime_config.enabled,
            popularity_metric_type=self.default_popularity_metric_type,
            authentication_required=self.authentication_requirement,
        )

    @abstractmethod
    async def check_availability(self) -> PlatformAvailabilityReport:
        """Probe platform accessibility honestly without bypassing access controls."""

    @abstractmethod
    async def discover_categories(self) -> tuple[list[PlatformCategory], PlatformAvailabilityReport]:
        """Dynamically discover all live categories/genres from this platform."""

    @abstractmethod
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
        """Crawl all pages for selected categories with independent rate limiting & checkpoints."""


def resolve_platform_category_selection(
    platform_categories: list[PlatformCategory],
    *,
    include_ids: Optional[Iterable[str]] = None,
    exclude_ids: Optional[Iterable[str]] = None,
    select_all: bool = False,
) -> tuple[list[PlatformCategory], list[str]]:
    """Resolve include/exclude selections within a single platform cleanly.

    Accepts either raw `category_id` (e.g. `'ACTION'`, `'10:122'`) or qualified IDs
    (`'naver_webtoon::ACTION'`, `'kakao_page::10:122'`).
    """
    if not platform_categories:
        return [], []

    platform_id = platform_categories[0].platform
    by_id: dict[str, PlatformCategory] = {c.category_id: c for c in platform_categories}
    children_by_parent: dict[str, list[PlatformCategory]] = {}
    for c in platform_categories:
        if c.parent_category_id:
            children_by_parent.setdefault(c.parent_category_id, []).append(c)

    def _strip_prefix(raw: str) -> Optional[str]:
        s = raw.strip()
        if not s:
            return None
        if "::" in s:
            p, cid = s.split("::", 1)
            if p != platform_id:
                return None
            return cid
        return s

    excluded_set: set[str] = set()
    for raw in exclude_ids or []:
        cid = _strip_prefix(str(raw))
        if cid and cid in by_id:
            excluded_set.add(cid)
            for child in children_by_parent.get(cid, []):
                excluded_set.add(child.category_id)

    included_ids: list[str] = []
    if select_all or any(str(x).strip().upper() in ("ALL", f"{platform_id.upper()}::ALL") for x in (include_ids or [])):
        for c in platform_categories:
            if c.is_root and children_by_parent.get(c.category_id):
                continue
            included_ids.append(c.category_id)
    else:
        for raw in include_ids or []:
            cid = _strip_prefix(str(raw))
            if not cid or cid not in by_id:
                continue
            cat = by_id[cid]
            kids = children_by_parent.get(cat.category_id, [])
            if cat.is_root and kids:
                for child in kids:
                    if child.category_id not in included_ids:
                        included_ids.append(child.category_id)
            elif cat.category_id not in included_ids:
                included_ids.append(cat.category_id)

    resolved = [by_id[cid] for cid in included_ids if cid not in excluded_set and cid in by_id]
    return resolved, sorted(excluded_set)
