"""Data models shared across KakaoPage crawler, Comick matcher, database, and exporters."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class Category:
    """Represents a dynamically discovered KakaoPage category or subcategory."""

    category_id: str  # Composite unique ID: "{category_uid}:{subcategory_uid}" (e.g. "10:112")
    category_uid: int  # Root category UID (10=Webtoon, 11=Webnovel, 16=Book)
    subcategory_uid: int  # 0 for root "All", otherwise genre UID (e.g. 115=Fantasy)
    screen_uid: int  # BFF screen UID (e.g. 82, 84, 80)
    category_name: str  # Original Korean name (e.g. "웹툰 - 무협")
    category_name_en: str = ""  # English translation (e.g. "Comic - Martial Arts")
    parent_category_id: Optional[str] = None  # e.g. "10:0" for subcategories, None for roots
    total_count_estimate: Optional[int] = None
    is_root: bool = False

    @property
    def display_label(self) -> str:
        en = f" ({self.category_name_en})" if self.category_name_en else ""
        cnt = f" [{self.total_count_estimate:,}]" if self.total_count_estimate is not None else ""
        return f"{self.category_name}{en}{cnt}"


@dataclass
class KakaoTitle:
    """Represents a unique work discovered on KakaoPage."""

    kakao_id: str  # KakaoPage series_id stored as string for safety
    korean_title: str
    kakao_url: str
    category_id: str  # Primary discovered category_id (e.g. "10:112")
    category_name: str = ""  # Human-readable category label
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


@dataclass
class CrawlState:
    """Persistent pagination checkpoint for a category crawl."""

    category_id: str
    execution_id: str
    current_page: int = 0
    current_cursor: Optional[str] = None
    last_completed_page: int = -1
    total_pages_discovered: Optional[int] = None
    expected_total_items: Optional[int] = None
    items_collected: int = 0
    status: str = "pending"  # pending | running | completed | partial_cutoff | failed
    last_error: Optional[str] = None
    updated_at: str = ""


@dataclass
class ComickResult:
    """Comick.dev verification and matching outcome for one KakaoPage title."""

    kakao_id: str
    match_status: str  # Found - Chapters Available | Found - Incomplete Coverage | Found - No Chapters Available | Not found on Comick | Uncertain - Manual Verification | Error - Search Failed
    comick_status_bucket: str  # Found | Not Found | Uncertain | Error
    comick_id: Optional[str] = None  # Comick numeric ID or hid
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


@dataclass
class ExecutionRecord:
    """Tracks each execution run in execution_history."""

    execution_id: str
    start_time: str
    end_time: Optional[str] = None
    selected_categories: list[str] = field(default_factory=list)
    excluded_categories: list[str] = field(default_factory=list)
    total_titles: int = 0
    status: str = "running"  # running | completed | completed_with_warnings | failed | interrupted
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

    def to_dict(self) -> dict[str, Any]:
        return {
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
