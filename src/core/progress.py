"""Live progress and performance metrics tracking for CLI and Colab environments."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.table import Table


@dataclass
class ProgressMetrics:
    """Tracks every operational metric across KakaoPage crawling and Comick comparison."""

    phase: str = "Initializing"
    total_categories_selected: int = 0
    categories_completed: int = 0
    pages_discovered: int = 0
    pages_processed: int = 0
    titles_discovered: int = 0
    unique_titles: int = 0
    duplicate_titles_removed: int = 0
    titles_awaiting_comick: int = 0
    titles_comick_processed: int = 0
    titles_matched: int = 0
    titles_not_found: int = 0
    titles_uncertain: int = 0
    requests_completed: int = 0
    failed_requests: int = 0
    start_monotonic: float = field(default_factory=time.monotonic)
    phase_start_monotonic: float = field(default_factory=time.monotonic)

    def set_phase(self, phase: str) -> None:
        self.phase = phase
        self.phase_start_monotonic = time.monotonic()

    @property
    def elapsed_seconds(self) -> float:
        return max(0.001, time.monotonic() - self.start_monotonic)

    @property
    def phase_elapsed_seconds(self) -> float:
        return max(0.001, time.monotonic() - self.phase_start_monotonic)

    @property
    def current_speed_per_sec(self) -> float:
        if "Comick" in self.phase:
            return self.titles_comick_processed / self.phase_elapsed_seconds
        if "Kakao" in self.phase:
            return self.pages_processed / self.phase_elapsed_seconds
        return self.requests_completed / self.elapsed_seconds

    @property
    def eta_seconds(self) -> Optional[float]:
        if "Comick" in self.phase:
            remaining = max(0, self.titles_awaiting_comick - self.titles_comick_processed)
            rate = self.titles_comick_processed / self.phase_elapsed_seconds
            return (remaining / rate) if rate > 0.01 else None
        if "Kakao" in self.phase and self.pages_discovered > self.pages_processed:
            remaining = self.pages_discovered - self.pages_processed
            rate = self.pages_processed / self.phase_elapsed_seconds
            return (remaining / rate) if rate > 0.01 else None
        return None

    def format_eta(self) -> str:
        eta = self.eta_seconds
        if eta is None:
            return "--"
        secs = int(round(eta))
        mins, rem = divmod(secs, 60)
        hrs, mins = divmod(mins, 60)
        if hrs > 0:
            return f"{hrs}h {mins:02d}m {rem:02d}s"
        if mins > 0:
            return f"{mins}m {rem:02d}s"
        return f"{rem}s"

    def to_dict(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "total_categories_selected": self.total_categories_selected,
            "categories_completed": self.categories_completed,
            "pages_discovered": self.pages_discovered,
            "pages_processed": self.pages_processed,
            "titles_discovered": self.titles_discovered,
            "unique_titles": self.unique_titles,
            "duplicate_titles_removed": self.duplicate_titles_removed,
            "titles_awaiting_comick": self.titles_awaiting_comick,
            "titles_comick_processed": self.titles_comick_processed,
            "titles_matched": self.titles_matched,
            "titles_not_found": self.titles_not_found,
            "titles_uncertain": self.titles_uncertain,
            "requests_completed": self.requests_completed,
            "failed_requests": self.failed_requests,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
            "speed_per_sec": round(self.current_speed_per_sec, 2),
            "eta": self.format_eta(),
        }


class ProgressDisplay:
    """Renders live execution stats via Rich Live (CLI) or periodic callbacks (Colab/tests)."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        use_rich_live: bool = True,
        callback: Optional[Callable[[ProgressMetrics], None]] = None,
        console: Optional[Console] = None,
    ) -> None:
        self.metrics = ProgressMetrics()
        self.enabled = enabled
        self.use_rich_live = use_rich_live
        self.callback = callback
        self.console = console or Console()
        self._live: Optional[Live] = None
        self._last_callback_ts = 0.0

    def _build_panel(self) -> Panel:
        m = self.metrics
        table = Table.grid(padding=(0, 2))
        table.add_column(style="bold cyan", justify="right")
        table.add_column(style="white")
        table.add_column(style="bold cyan", justify="right")
        table.add_column(style="white")

        unit = "titles/s" if "Comick" in m.phase else ("pages/s" if "Kakao" in m.phase else "req/s")
        table.add_row(
            "Categories:",
            f"{m.categories_completed} / {m.total_categories_selected}",
            "Comick Awaiting:",
            f"{max(0, m.titles_awaiting_comick - m.titles_comick_processed):,}",
        )
        table.add_row(
            "Pages:",
            f"{m.pages_processed:,} / {m.pages_discovered:,}",
            "Comick Matched:",
            f"{m.titles_matched:,}",
        )
        table.add_row(
            "Titles Discovered:",
            f"{m.titles_discovered:,}",
            "Not Found on Comick:",
            f"{m.titles_not_found:,}",
        )
        table.add_row(
            "Unique Titles:",
            f"{m.unique_titles:,}",
            "Uncertain Matches:",
            f"{m.titles_uncertain:,}",
        )
        table.add_row(
            "Duplicates Removed:",
            f"{m.duplicate_titles_removed:,}",
            "Requests (OK / Fail):",
            f"{m.requests_completed:,} / {m.failed_requests:,}",
        )
        table.add_row(
            "Speed:",
            f"{m.current_speed_per_sec:.2f} {unit}",
            "Est. Remaining:",
            m.format_eta(),
        )
        return Panel(table, title=f"[bold green]{m.phase}[/bold green]", border_style="blue")

    def start(self) -> None:
        if self.enabled and self.use_rich_live:
            self._live = Live(self._build_panel(), console=self.console, refresh_per_second=4, transient=False)
            self._live.start()

    def refresh(self, force: bool = False) -> None:
        if not self.enabled:
            return
        if self._live is not None:
            self._live.update(self._build_panel())
        if self.callback is not None:
            now = time.monotonic()
            if force or (now - self._last_callback_ts) >= 1.0:
                self._last_callback_ts = now
                self.callback(self.metrics)

    def stop(self) -> None:
        if self._live is not None:
            self._live.update(self._build_panel())
            self._live.stop()
            self._live = None
        if self.callback is not None:
            self.callback(self.metrics)

    def __enter__(self) -> "ProgressDisplay":
        self.start()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.stop()
