"""Unified multi-platform and KakaoPage data models."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


# ---------------------------------------------------------------------------
# Popularity Metric Taxonomy (strictly distinguishable — never conflated!)
# ---------------------------------------------------------------------------
METRIC_KAKAO_VIEWS = "kakao_views"
METRIC_KAKAO_WEBTOON_VIEWS = "kakao_webtoon_views"
METRIC_MRBLUE_VIEWS = "mrblue_views"
METRIC_NAVER_FAVORITE_COUNT = "naver_favorite_count"
METRIC_NAVER_POPULARITY_RANK = "naver_popularity_rank"
METRIC_NAVER_SERIES_DOWNLOADS = "naver_series_downloads"
METRIC_NAVER_SERIES_SALES_RANK = "naver_series_sales_rank"
METRIC_RIDI_REVIEW_COUNT = "ridi_review_count"
METRIC_RIDI_BESTSELLER_RANK = "ridi_bestseller_rank"
METRIC_UNAVAILABLE = "unavailable"

RANK_BASED_METRICS = frozenset(
    {
        METRIC_NAVER_POPULARITY_RANK,
        METRIC_NAVER_SERIES_SALES_RANK,
        METRIC_RIDI_BESTSELLER_RANK,
    }
)


def is_higher_better_metric(metric_type: str) -> bool:
    """Return True if a larger numeric value means higher popularity (False for 1-based ranks)."""
    return metric_type not in RANK_BASED_METRICS


# ---------------------------------------------------------------------------
# Unified Multi-Platform Models
# ---------------------------------------------------------------------------


@dataclass
class PlatformCategory:
    """Platform-scoped dynamically discovered category or genre."""

    platform: str  # e.g. 'kakao_page', 'naver_webtoon', 'naver_series', 'ridi', 'kakao_webtoon', 'mrblue'
    category_id: str  # Platform-native unique ID (e.g. '10:122', 'ACTION', 'comic:90', 'webtoon:action')
    category_name: str  # Original Korean name
    category_name_en: str = ""
    parent_category_id: Optional[str] = None
    total_count_estimate: Optional[int] = None
    is_root: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def qualified_id(self) -> str:
        """Globally unique platform-prefixed category identifier (e.g. 'naver_webtoon::ACTION')."""
        return f"{self.platform}::{self.category_id}"

    @property
    def display_label(self) -> str:
        en = f" ({self.category_name_en})" if self.category_name_en else ""
        cnt = f" [{self.total_count_estimate:,}]" if self.total_count_estimate is not None else ""
        return f"{self.category_name}{en}{cnt}"


@dataclass
class PlatformTitle:
    """Unified normalized work listing preserving source platform & exact popularity metric type."""

    platform: str  # Source platform identifier
    platform_title_id: str  # Source-native unique work ID (string)
    korean_title: str
    title_url: str
    category_id: str
    category_name: str = ""
    category_name_en: str = ""
    alternative_titles: list[str] = field(default_factory=list)
    authors: str = ""
    # Popularity fields — strictly typed, NEVER mixed across incompatible metrics!
    popularity_raw: Optional[str] = None
    popularity_numeric: Optional[float] = None
    popularity_metric_type: str = METRIC_UNAVAILABLE
    popularity_display: Optional[str] = None  # Original displayed value as exposed by platform
    platform_rank: Optional[int] = None       # Computed rank within this platform (1 = highest)
    platform_percentile: Optional[float] = None  # Optional normalized within-platform score (0..100)
    episode_count: Optional[int] = None
    is_completed: Optional[bool] = None
    age_grade: Optional[int] = None
    discovery_timestamp: str = ""
    platform_metadata: dict[str, Any] = field(default_factory=dict)
    # Multi-category & cross-platform identity fields
    category_ids: list[str] = field(default_factory=list)
    category_labels: list[str] = field(default_factory=list)
    work_id: Optional[str] = None  # Unified cross-platform work identity (set by deduplicator)

    @property
    def global_key(self) -> str:
        """Unique listing key preserving every platform-specific record (`platform:platform_title_id`)."""
        return f"{self.platform}:{self.platform_title_id}"

    def to_kakao_title(self) -> "KakaoTitle":
        """Adapter for compatibility with Kakao-specific matching/export helpers."""
        vc: Optional[int] = None
        if self.popularity_numeric is not None and self.popularity_metric_type in (
            METRIC_KAKAO_VIEWS,
            METRIC_KAKAO_WEBTOON_VIEWS,
            METRIC_MRBLUE_VIEWS,
        ):
            vc = int(round(self.popularity_numeric))
        return KakaoTitle(
            kakao_id=self.platform_title_id if self.platform == "kakao_page" else self.global_key,
            korean_title=self.korean_title,
            kakao_url=self.title_url,
            category_id=self.category_id,
            category_name=self.category_name,
            category_name_en=self.category_name_en,
            root_category_uid=self.platform_metadata.get("root_category_uid"),
            sub_category_uid=self.platform_metadata.get("sub_category_uid"),
            alternative_titles=list(self.alternative_titles),
            authors=self.authors,
            view_count_raw=self.popularity_raw,
            view_count=vc,
            episode_count=self.episode_count,
            is_completed=self.is_completed,
            age_grade=self.age_grade,
            discovery_timestamp=self.discovery_timestamp,
            category_ids=list(self.category_ids or [self.category_id]),
            category_labels=list(self.category_labels),
        )


@dataclass
class PlatformCrawlState:
    """Independent per-platform, per-category pagination checkpoint."""

    execution_id: str
    platform: str
    category_id: str
    current_page: int = 0
    current_cursor: Optional[str] = None
    last_completed_page: int = -1
    total_pages_discovered: Optional[int] = None
    expected_total_items: Optional[int] = None
    items_collected: int = 0
    status: str = "pending"  # pending | running | completed | partial_cutoff | unavailable | failed
    last_error: Optional[str] = None
    updated_at: str = ""


@dataclass
class PlatformAvailabilityReport:
    """Honest capability, accessibility, and limitation diagnostic for one platform connector."""

    platform: str
    display_name: str
    enabled: bool = True
    accessible: bool = False
    category_discovery_available: bool = False
    pagination_supported: bool = False
    title_extraction_available: bool = False
    popularity_extraction_available: bool = False
    popularity_metric_type: str = METRIC_UNAVAILABLE
    comick_comparison_compatible: bool = True
    authentication_required: str = "None (public endpoints)"
    status: str = "pending"  # ok | degraded | unavailable | failed | skipped
    categories_discovered: int = 0
    categories_selected: int = 0
    titles_discovered: int = 0
    pages_processed: int = 0
    failed_pages: int = 0
    technical_limitations: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "display_name": self.display_name,
            "enabled": self.enabled,
            "accessible": self.accessible,
            "category_discovery_available": self.category_discovery_available,
            "pagination_supported": self.pagination_supported,
            "title_extraction_available": self.title_extraction_available,
            "popularity_extraction_available": self.popularity_extraction_available,
            "popularity_metric_type": self.popularity_metric_type,
            "comick_comparison_compatible": self.comick_comparison_compatible,
            "authentication_required": self.authentication_required,
            "status": self.status,
            "categories_discovered": self.categories_discovered,
            "categories_selected": self.categories_selected,
            "titles_discovered": self.titles_discovered,
            "pages_processed": self.pages_processed,
            "failed_pages": self.failed_pages,
            "technical_limitations": self.technical_limitations,
            "errors": self.errors,
        }


@dataclass
class CrossPlatformMatch:
    """Links two platform listings representing the same (or potentially same) Korean work."""

    work_id: str
    platform_a: str
    title_id_a: str
    title_a: str
    url_a: str
    authors_a: str
    platform_b: str
    title_id_b: str
    title_b: str
    url_b: str
    authors_b: str
    similarity_score: float
    match_status: str  # Confirmed | Uncertain
    match_reason: str


# ---------------------------------------------------------------------------
# Legacy / Single-Platform KakaoPage Models (preserved for backward compatibility)
# ---------------------------------------------------------------------------


@dataclass
class Category:
    """Represents a dynamically discovered KakaoPage category or subcategory."""

    category_id: str
    category_uid: int
    subcategory_uid: int
    screen_uid: int
    category_name: str
    category_name_en: str = ""
    parent_category_id: Optional[str] = None
    total_count_estimate: Optional[int] = None
    is_root: bool = False

    @property
    def display_label(self) -> str:
        en = f" ({self.category_name_en})" if self.category_name_en else ""
        cnt = f" [{self.total_count_estimate:,}]" if self.total_count_estimate is not None else ""
        return f"{self.category_name}{en}{cnt}"

    def to_platform_category(self, platform: str = "kakao_page") -> PlatformCategory:
        return PlatformCategory(
            platform=platform,
            category_id=self.category_id,
            category_name=self.category_name,
            category_name_en=self.category_name_en,
            parent_category_id=self.parent_category_id,
            total_count_estimate=self.total_count_estimate,
            is_root=self.is_root,
            metadata={
                "category_uid": self.category_uid,
                "subcategory_uid": self.subcategory_uid,
                "screen_uid": self.screen_uid,
            },
        )


@dataclass
class KakaoTitle:
    """Represents a unique work discovered on KakaoPage."""

    kakao_id: str
    korean_title: str
    kakao_url: str
    category_id: str
    category_name: str = ""
    category_name_en: str = ""
    root_category_uid: Optional[int] = None
    sub_category_uid: Optional[int] = None
    alternative_titles: list[str] = field(default_factory=list)
    authors: str = ""
    view_count_raw: Optional[str] = None
    view_count: Optional[int] = None
    episode_count: Optional[int] = None
    is_completed: Optional[bool] = None
    age_grade: Optional[int] = None
    discovery_timestamp: str = ""
    category_ids: list[str] = field(default_factory=list)
    category_labels: list[str] = field(default_factory=list)

    def to_platform_title(self, platform: str = "kakao_page") -> PlatformTitle:
        metric = METRIC_KAKAO_VIEWS if platform == "kakao_page" else METRIC_KAKAO_WEBTOON_VIEWS
        if self.view_count is None:
            metric = METRIC_UNAVAILABLE
        return PlatformTitle(
            platform=platform,
            platform_title_id=self.kakao_id,
            korean_title=self.korean_title,
            title_url=self.kakao_url,
            category_id=self.category_id,
            category_name=self.category_name,
            category_name_en=self.category_name_en,
            alternative_titles=list(self.alternative_titles),
            authors=self.authors,
            popularity_raw=self.view_count_raw,
            popularity_numeric=float(self.view_count) if self.view_count is not None else None,
            popularity_metric_type=metric,
            popularity_display=self.view_count_raw,
            episode_count=self.episode_count,
            is_completed=self.is_completed,
            age_grade=self.age_grade,
            discovery_timestamp=self.discovery_timestamp,
            platform_metadata={
                "root_category_uid": self.root_category_uid,
                "sub_category_uid": self.sub_category_uid,
            },
            category_ids=list(self.category_ids or [self.category_id]),
            category_labels=list(self.category_labels),
        )


@dataclass
class CrawlState:
    """Persistent pagination checkpoint for a KakaoPage category crawl."""

    category_id: str
    execution_id: str
    current_page: int = 0
    current_cursor: Optional[str] = None
    last_completed_page: int = -1
    total_pages_discovered: Optional[int] = None
    expected_total_items: Optional[int] = None
    items_collected: int = 0
    status: str = "pending"
    last_error: Optional[str] = None
    updated_at: str = ""


@dataclass
class ComickResult:
    """Comick.dev verification and matching outcome for one title or unified work."""

    kakao_id: str  # Listing key: kakao_id for legacy KakaoPage runs, or 'platform:title_id' for multi-platform
    match_status: str
    comick_status_bucket: str
    comick_id: Optional[str] = None
    comick_hid: Optional[str] = None
    comick_slug: Optional[str] = None
    comick_title: Optional[str] = None
    comick_alt_titles: list[str] = field(default_factory=list)
    comick_url: Optional[str] = None
    comick_country: Optional[str] = None
    match_score: float = 0.0
    match_stage: str = ""
    uncertainty_reason: str = ""
    latest_chapter: Optional[str] = None
    chapter_count: Optional[int] = None
    en_chapter_count: Optional[int] = None
    translation_completed: Optional[bool] = None
    available_languages: list[str] = field(default_factory=list)
    scanlation_groups: list[str] = field(default_factory=list)
    kakao_id_verified: bool = False
    verification_timestamp: str = ""
    raw_error: Optional[str] = None
    source_platform: str = "kakao_page"
    source_title: str = ""
    work_id: Optional[str] = None


@dataclass
class ExecutionRecord:
    """Tracks each execution run in execution_history."""

    execution_id: str
    start_time: str
    end_time: Optional[str] = None
    selected_categories: list[str] = field(default_factory=list)
    excluded_categories: list[str] = field(default_factory=list)
    total_titles: int = 0
    status: str = "running"
    output_dir: Optional[str] = None
    notes: Optional[str] = None


@dataclass
class CategoryIntegrityReport:
    """Diagnostic completeness report for a single crawled category."""

    category_id: str
    category_name: str
    expected_total: Optional[int] = None
    pages_discovered: int = 0
    pages_processed: int = 0
    failed_pages: list[int] = field(default_factory=list)
    raw_items_seen: int = 0
    unique_titles_collected: int = 0
    duplicates_skipped: int = 0
    used_uncapped_fallback: bool = False
    used_multi_slice_fallback: bool = False
    server_cutoff_detected: bool = False
    status: str = "completed"
    warnings: list[str] = field(default_factory=list)
    platform: str = "kakao_page"

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "category_id": self.category_id,
            "category_name": self.category_name,
            "expected_total": self.expected_total,
            "pages_discovered": self.pages_discovered,
            "pages_processed": self.pages_processed,
            "failed_pages": self.failed_pages,
            "raw_items_seen": self.raw_items_seen,
            "unique_titles_collected": self.unique_titles_collected,
            "duplicates_skipped": self.duplicates_skipped,
            "used_uncapped_fallback": self.used_uncapped_fallback,
            "used_multi_slice_fallback": self.used_multi_slice_fallback,
            "server_cutoff_detected": self.server_cutoff_detected,
            "status": self.status,
            "warnings": self.warnings,
        }
