"""Typed configuration management with YAML loading, per-platform configs, and runtime overrides."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

import yaml


@dataclass
class ProjectConfig:
    name: str = "KakaoPage_Comick_Analyzer"
    timezone: str = "local"


@dataclass
class PathsConfig:
    base_dir: str = "."
    database_file: str = "database/analyzer_state.db"
    outputs_dir: str = "outputs"
    logs_dir: str = "logs"

    def resolve_base(self) -> Path:
        return Path(self.base_dir).expanduser().resolve()

    def resolve_database_path(self) -> Path:
        p = Path(self.database_file)
        return p if p.is_absolute() else (self.resolve_base() / p)

    def resolve_outputs_dir(self) -> Path:
        p = Path(self.outputs_dir)
        return p if p.is_absolute() else (self.resolve_base() / p)

    def resolve_logs_dir(self) -> Path:
        p = Path(self.logs_dir)
        return p if p.is_absolute() else (self.resolve_base() / p)


@dataclass
class PlatformRuntimeConfig:
    """Independent runtime controls (enabled, concurrency, rate limit, retries) for any platform connector."""

    enabled: bool = True
    display_name: str = ""
    concurrency: int = 4
    detail_concurrency: int = 4
    requests_per_second: float = 5.0
    burst_size: int = 8
    timeout_seconds: float = 20.0
    max_retries: int = 4
    retry_backoff_base: float = 1.2
    retry_backoff_max: float = 25.0
    fetch_details: bool = False
    max_pages_per_category: Optional[int] = None


def _default_platforms_config() -> dict[str, PlatformRuntimeConfig]:
    return {
        "kakao_page": PlatformRuntimeConfig(
            enabled=True,
            display_name="KakaoPage (카카오페이지)",
            concurrency=6,
            detail_concurrency=6,
            requests_per_second=8.0,
            burst_size=10,
            fetch_details=False,
        ),
        "naver_webtoon": PlatformRuntimeConfig(
            enabled=True,
            display_name="Naver Webtoon (네이버 웹툰)",
            concurrency=4,
            detail_concurrency=6,
            requests_per_second=6.0,
            burst_size=8,
            fetch_details=True,
        ),
        "naver_series": PlatformRuntimeConfig(
            enabled=True,
            display_name="Naver Series (네이버 시리즈)",
            concurrency=3,
            detail_concurrency=4,
            requests_per_second=4.0,
            burst_size=6,
            fetch_details=False,
        ),
        "kakao_webtoon": PlatformRuntimeConfig(
            enabled=True,
            display_name="Kakao Webtoon (카카오웹툰 — Migrated Hub)",
            concurrency=4,
            detail_concurrency=4,
            requests_per_second=6.0,
            burst_size=8,
            fetch_details=False,
        ),
        "mrblue": PlatformRuntimeConfig(
            enabled=True,
            display_name="MrBlue (미스터블루)",
            concurrency=3,
            detail_concurrency=3,
            requests_per_second=4.0,
            burst_size=6,
            fetch_details=False,
        ),
        "ridi": PlatformRuntimeConfig(
            enabled=True,
            display_name="RIDI (리디북스)",
            concurrency=2,
            detail_concurrency=2,
            requests_per_second=2.0,
            burst_size=4,
            max_retries=2,
            fetch_details=False,
        ),
    }


@dataclass
class KakaoConfig:
    base_url: str = "https://bff-page.kakao.com"
    web_url: str = "https://page.kakao.com"
    page_size: int = 24
    default_sort_type: str = "UPDATE"
    completed_only: bool = False
    category_concurrency: int = 3
    pagination_concurrency: int = 6
    detail_concurrency: int = 6
    requests_per_second: float = 8.0
    burst_size: int = 10
    timeout_seconds: float = 20.0
    max_retries: int = 4
    retry_backoff_base: float = 1.2
    retry_backoff_max: float = 20.0
    empty_page_retries: int = 3
    fetch_details_for_missing_views: bool = True
    fetch_all_details: bool = False
    enable_uncapped_webtoon_fallback: bool = True
    enable_multi_slice_fallback: bool = True
    max_pages_per_category: Optional[int] = None


@dataclass
class ComickConfig:
    api_base_url: str = "https://api.comick.dev"
    web_base_url: str = "https://comick.dev"
    search_limit: int = 15
    preferred_language: str = "en"
    search_concurrency: int = 4
    detail_concurrency: int = 4
    requests_per_second: float = 3.0
    burst_size: int = 6
    timeout_seconds: float = 20.0
    max_retries: int = 4
    retry_backoff_base: float = 1.5
    retry_backoff_max: float = 30.0
    min_ratelimit_remaining_pause: int = 5
    cache_ttl_days: int = 7


@dataclass
class MatchingConfig:
    very_high_confidence_threshold: float = 95.0
    high_confidence_threshold: float = 85.0
    possible_match_threshold: float = 70.0
    auto_accept_threshold: float = 95.0
    incomplete_chapter_gap_ratio: float = 0.20
    incomplete_chapter_min_gap: int = 5
    verify_top_candidates_via_detail: bool = True


@dataclass
class DeduplicationConfig:
    auto_merge_threshold: float = 95.0
    uncertain_review_threshold: float = 78.0
    author_boost: float = 8.0


@dataclass
class ExecutionConfig:
    resume: bool = True
    refresh_kakao_titles: bool = False
    refresh_comick: bool = False
    compare_new_only: bool = False
    export_excel: bool = True
    export_combined_history: bool = False
    log_level: str = "INFO"


@dataclass
class AppConfig:
    project: ProjectConfig = field(default_factory=ProjectConfig)
    paths: PathsConfig = field(default_factory=PathsConfig)
    platforms: dict[str, PlatformRuntimeConfig] = field(default_factory=_default_platforms_config)
    kakao: KakaoConfig = field(default_factory=KakaoConfig)
    comick: ComickConfig = field(default_factory=ComickConfig)
    matching: MatchingConfig = field(default_factory=MatchingConfig)
    deduplication: DeduplicationConfig = field(default_factory=DeduplicationConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)

    def get_platform_config(self, platform_id: str) -> PlatformRuntimeConfig:
        if platform_id not in self.platforms:
            self.platforms[platform_id] = PlatformRuntimeConfig(display_name=platform_id)
        return self.platforms[platform_id]

    def enabled_platform_ids(self) -> list[str]:
        return [pid for pid, pcfg in self.platforms.items() if pcfg.enabled]

    def now(self) -> datetime:
        """Return a timezone-aware current timestamp respecting project.timezone."""
        tz_spec = (self.project.timezone or "local").strip()
        if tz_spec.lower() == "local":
            return datetime.now().astimezone()
        if tz_spec.upper() == "UTC":
            return datetime.now(timezone.utc)
        try:
            return datetime.now(ZoneInfo(tz_spec))
        except Exception:
            return datetime.now().astimezone()

    def ensure_directories(self) -> None:
        self.paths.resolve_database_path().parent.mkdir(parents=True, exist_ok=True)
        self.paths.resolve_outputs_dir().mkdir(parents=True, exist_ok=True)
        self.paths.resolve_logs_dir().mkdir(parents=True, exist_ok=True)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _merge_dataclass(instance: Any, data: Optional[dict[str, Any]]) -> Any:
    if not data:
        return instance
    valid_fields = set(instance.__dataclass_fields__.keys())
    for key, value in data.items():
        if key in valid_fields:
            setattr(instance, key, value)
    return instance


def _merge_platforms(
    platforms_dict: dict[str, PlatformRuntimeConfig],
    raw_platforms: Optional[dict[str, Any]],
) -> None:
    if not isinstance(raw_platforms, dict):
        return
    for pid, pdata in raw_platforms.items():
        if not isinstance(pdata, dict):
            continue
        if pid not in platforms_dict:
            platforms_dict[pid] = PlatformRuntimeConfig(display_name=pid)
        _merge_dataclass(platforms_dict[pid], pdata)


def load_config(
    config_path: Optional[str | Path] = None,
    overrides: Optional[dict[str, dict[str, Any]]] = None,
) -> AppConfig:
    """Load configuration from YAML file (if present) and apply optional overrides."""
    cfg = AppConfig()
    if config_path is not None:
        path = Path(config_path)
        if path.exists():
            with path.open("r", encoding="utf-8") as fh:
                raw = yaml.safe_load(fh) or {}
            if not isinstance(raw, dict):
                raise ValueError(f"Invalid YAML configuration in {path}: expected mapping")
            _merge_dataclass(cfg.project, raw.get("project"))
            _merge_dataclass(cfg.paths, raw.get("paths"))
            _merge_platforms(cfg.platforms, raw.get("platforms"))
            _merge_dataclass(cfg.kakao, raw.get("kakao"))
            _merge_dataclass(cfg.comick, raw.get("comick"))
            _merge_dataclass(cfg.matching, raw.get("matching"))
            _merge_dataclass(cfg.deduplication, raw.get("deduplication"))
            _merge_dataclass(cfg.execution, raw.get("execution"))

    if overrides:
        for section, values in overrides.items():
            if section == "platforms" and isinstance(values, dict):
                _merge_platforms(cfg.platforms, values)
                continue
            target = getattr(cfg, section, None)
            if target is not None and isinstance(values, dict):
                _merge_dataclass(target, values)

    return cfg
