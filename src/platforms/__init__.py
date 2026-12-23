"""Extensible multi-platform connector registry.

Adding a future Korean platform connector requires only subclassing `PlatformConnector`
and calling `registry.register(MyNewConnector)` — zero core application rewrites.
"""

from __future__ import annotations

from typing import Optional, Type

from src.core.config import AppConfig
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.platforms.base import PlatformConnector
from src.platforms.kakao_page.connector import KakaoPageConnector
from src.platforms.kakao_webtoon.connector import KakaoWebtoonConnector
from src.platforms.mrblue.connector import MrBlueConnector
from src.platforms.naver_series.connector import NaverSeriesConnector
from src.platforms.naver_webtoon.connector import NaverWebtoonConnector
from src.platforms.ridi.connector import RidiConnector


class PlatformRegistry:
    """Registry mapping platform IDs to independent PlatformConnector implementations."""

    def __init__(self) -> None:
        self._connectors: dict[str, Type[PlatformConnector]] = {}

    def register(self, connector_cls: Type[PlatformConnector]) -> None:
        pid = connector_cls.platform_id
        if not pid:
            raise ValueError(f"Connector class {connector_cls.__name__} must define a non-empty platform_id.")
        self._connectors[pid] = connector_cls

    def unregister(self, platform_id: str) -> None:
        self._connectors.pop(platform_id, None)

    def list_platform_ids(self) -> list[str]:
        return list(self._connectors.keys())

    def get_class(self, platform_id: str) -> Type[PlatformConnector]:
        if platform_id not in self._connectors:
            raise KeyError(
                f"Unknown platform '{platform_id}'. Registered platforms: {', '.join(self._connectors.keys())}"
            )
        return self._connectors[platform_id]

    def create(
        self,
        platform_id: str,
        config: AppConfig,
        db: AnalyzerDatabase,
        *,
        progress: Optional[ProgressDisplay] = None,
    ) -> PlatformConnector:
        cls = self.get_class(platform_id)
        return cls(config, db, progress=progress)

    def report_filename_for(self, platform_id: str) -> str:
        if platform_id in self._connectors and self._connectors[platform_id].report_filename:
            return self._connectors[platform_id].report_filename
        return f"{platform_id}_titles.csv"


def get_default_registry() -> PlatformRegistry:
    """Return a registry populated with all 6 built-in Korean platform connectors."""
    reg = PlatformRegistry()
    reg.register(KakaoPageConnector)
    reg.register(NaverWebtoonConnector)
    reg.register(NaverSeriesConnector)
    reg.register(KakaoWebtoonConnector)
    reg.register(MrBlueConnector)
    reg.register(RidiConnector)
    return reg


__all__ = [
    "PlatformConnector",
    "PlatformRegistry",
    "get_default_registry",
    "KakaoPageConnector",
    "NaverWebtoonConnector",
    "NaverSeriesConnector",
    "KakaoWebtoonConnector",
    "MrBlueConnector",
    "RidiConnector",
]
