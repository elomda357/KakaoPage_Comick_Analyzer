"""Google Colab helpers & ipywidgets UI (optional; core codebase has zero Colab dependency)."""

from __future__ import annotations

import platform
import shutil
import sys
from pathlib import Path
from typing import Any, Optional

from src.core.config import AppConfig
from src.core.progress import ProgressMetrics
from src.database.models import Category
from src.kakao.categories import resolve_category_selection


def check_environment_readiness(project_drive_dir: str | Path) -> dict[str, Any]:
    """Verify Python version, required libraries, Drive accessibility, and available disk space."""
    base = Path(project_drive_dir).expanduser().resolve()
    required_dirs = [
        base / "database",
        base / "logs",
        base / "executions",
    ]
    for d in required_dirs:
        d.mkdir(parents=True, exist_ok=True)

    # Verify write access
    probe_file = base / "logs" / ".write_test"
    probe_file.write_text("ok", encoding="utf-8")
    probe_file.unlink(missing_ok=True)

    usage = shutil.disk_usage(base)
    free_gb = round(usage.free / (1024**3), 2)
    total_gb = round(usage.total / (1024**3), 2)

    modules_ok: dict[str, bool] = {}
    for mod in ("httpx", "rapidfuzz", "pandas", "openpyxl", "yaml", "aiosqlite", "rich", "tenacity"):
        try:
            __import__(mod)
            modules_ok[mod] = True
        except ImportError:
            modules_ok[mod] = False

    return {
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "project_dir": str(base),
        "drive_accessible": True,
        "disk_free_gb": free_gb,
        "disk_total_gb": total_gb,
        "libraries": modules_ok,
        "all_libraries_ready": all(modules_ok.values()),
    }


class CategorySelectorWidget:
    """Interactive ipywidgets category selector preserving KakaoPage category IDs."""

    def __init__(self, all_categories: list[Category]) -> None:
        import ipywidgets as widgets  # Lazy import so CLI users do not need ipywidgets
        from IPython.display import display

        self._widgets = widgets
        self._display = display
        self.all_categories = all_categories
        self.selected_ids: list[str] = []
        self.excluded_ids: list[str] = []
        self.select_all: bool = False
        self.confirmed: bool = False

        # Separate root sections for clean grouped checkboxes
        self._include_checks: dict[str, Any] = {}
        self._exclude_checks: dict[str, Any] = {}

        groups: dict[str, list[Category]] = {}
        for c in all_categories:
            if c.is_root:
                continue
            parent = c.parent_category_id or "other"
            groups.setdefault(parent, []).append(c)

        root_names = {c.category_id: c.display_label for c in all_categories if c.is_root}

        include_boxes = []
        exclude_boxes = []
        for parent_id, children in groups.items():
            header = widgets.HTML(f"<b>{root_names.get(parent_id, parent_id)}</b>")
            inc_items = []
            exc_items = []
            for c in children:
                cb_inc = widgets.Checkbox(
                    value=(c.category_uid == 10),  # Default to Webtoons checked for convenience
                    description=f"[{c.category_id}] {c.display_label}",
                    indent=False,
                    layout=widgets.Layout(width="auto"),
                )
                cb_inc.observe(self._on_change, names="value")
                self._include_checks[c.category_id] = cb_inc
                inc_items.append(cb_inc)

                cb_exc = widgets.Checkbox(
                    value=False,
                    description=f"[{c.category_id}] {c.category_name} ({c.category_name_en})",
                    indent=False,
                    layout=widgets.Layout(width="auto"),
                )
                cb_exc.observe(self._on_change, names="value")
                self._exclude_checks[c.category_id] = cb_exc
                exc_items.append(cb_exc)

            include_boxes.append(widgets.VBox([header] + inc_items))
            exclude_boxes.append(widgets.VBox([header] + exc_items))

        btn_all = widgets.Button(description="Select All", button_style="info")
        btn_wt = widgets.Button(description="Webtoons Only", button_style="primary")
        btn_clear = widgets.Button(description="Clear All", button_style="warning")
        btn_confirm = widgets.Button(description="Confirm Selection", button_style="success")

        btn_all.on_click(self._on_select_all)
        btn_wt.on_click(self._on_webtoons_only)
        btn_clear.on_click(self._on_clear_all)
        btn_confirm.on_click(self._on_confirm)

        self._summary_html = widgets.HTML()
        exclude_accordion = widgets.Accordion(children=[widgets.VBox(exclude_boxes)])
        exclude_accordion.set_title(0, "Exclude Categories (Optional)")
        exclude_accordion.selected_index = None

        self.container = widgets.VBox(
            [
                widgets.HTML("<h3>KakaoPage Category Selector (Live Discovered)</h3>"),
                widgets.HBox([btn_all, btn_wt, btn_clear, btn_confirm]),
                widgets.VBox(include_boxes),
                exclude_accordion,
                self._summary_html,
            ]
        )
        self._sync_selection()

    def _sync_selection(self) -> None:
        self.selected_ids = [cid for cid, cb in self._include_checks.items() if cb.value]
        self.excluded_ids = [cid for cid, cb in self._exclude_checks.items() if cb.value]
        resolved, norm_exc = resolve_category_selection(
            self.all_categories,
            include_ids=self.selected_ids,
            exclude_ids=self.excluded_ids,
            select_all=False,
        )
        est_total = sum(c.total_count_estimate or 0 for c in resolved)
        status_badge = (
            "<span style='color:green;font-weight:bold;'>CONFIRMED</span>"
            if self.confirmed
            else "<span style='color:#666;'>Not yet confirmed (optional: click Confirm Selection)</span>"
        )
        items_preview = ", ".join(f"{c.category_name} [{c.category_id}]" for c in resolved[:12])
        if len(resolved) > 12:
            items_preview += f" ... (+{len(resolved) - 12} more)"
        self._summary_html.value = (
            f"<div style='padding:10px;border:1px solid #ccc;border-radius:6px;margin-top:8px;'>"
            f"<b>Selected:</b> {len(resolved)} Categories (~{est_total:,} titles est.) | "
            f"<b>Excluded:</b> {len(norm_exc)} | <b>Status:</b> {status_badge}<br/>"
            f"<small>{items_preview or 'None selected'}</small>"
            f"</div>"
        )

    def _on_change(self, _change: Any) -> None:
        self.confirmed = False
        self._sync_selection()

    def _on_select_all(self, _btn: Any) -> None:
        for cb in self._include_checks.values():
            cb.value = True
        self._sync_selection()

    def _on_webtoons_only(self, _btn: Any) -> None:
        wt_ids = {c.category_id for c in self.all_categories if c.category_uid == 10 and not c.is_root}
        for cid, cb in self._include_checks.items():
            cb.value = cid in wt_ids
        self._sync_selection()

    def _on_clear_all(self, _btn: Any) -> None:
        for cb in self._include_checks.values():
            cb.value = False
        for cb in self._exclude_checks.values():
            cb.value = False
        self.confirmed = False
        self._sync_selection()

    def _on_confirm(self, _btn: Any) -> None:
        self.confirmed = True
        self._sync_selection()

    def get_resolved_selection(self) -> tuple[list[Category], list[str]]:
        self._sync_selection()
        return resolve_category_selection(
            self.all_categories,
            include_ids=self.selected_ids,
            exclude_ids=self.excluded_ids,
            select_all=False,
        )

    def show(self) -> None:
        self._display(self.container)


class DiscoveryConfigWidget:
    """Interactive ipywidgets panel for Cell 3 configuration with sensible defaults."""

    def __init__(self, config: AppConfig) -> None:
        import ipywidgets as widgets
        from IPython.display import display

        self._display = display
        self.base_config = config

        self.w_kakao_conc = widgets.IntSlider(
            value=config.kakao.pagination_concurrency, min=1, max=12, description="Kakao Conc:"
        )
        self.w_comick_conc = widgets.IntSlider(
            value=config.comick.search_concurrency, min=1, max=10, description="Comick Conc:"
        )
        self.w_timeout = widgets.FloatSlider(
            value=config.kakao.timeout_seconds, min=5.0, max=60.0, step=5.0, description="Timeout (s):"
        )
        self.w_retries = widgets.IntSlider(
            value=config.kakao.max_retries, min=1, max=8, description="Retries:"
        )
        self.w_resume = widgets.Checkbox(value=config.execution.resume, description="Resume interrupted run")
        self.w_refresh_kakao = widgets.Checkbox(
            value=config.execution.refresh_kakao_titles, description="Refresh existing KakaoPage titles"
        )
        self.w_refresh_comick = widgets.Checkbox(
            value=config.execution.refresh_comick, description="Recheck ALL titles on Comick (ignore cache)"
        )
        self.w_new_only = widgets.Checkbox(
            value=config.execution.compare_new_only, description="Compare only newly discovered titles"
        )
        self.w_accept_thresh = widgets.FloatSlider(
            value=config.matching.auto_accept_threshold, min=75.0, max=100.0, step=1.0, description="Found >= %:"
        )
        self.w_possible_thresh = widgets.FloatSlider(
            value=config.matching.possible_match_threshold, min=50.0, max=90.0, step=1.0, description="Uncertain >= %:"
        )
        self.w_max_pages = widgets.IntText(
            value=0, description="Max pages/cat (0=ALL):"
        )
        self.w_combined_hist = widgets.Checkbox(
            value=config.execution.export_combined_history, description="Also export combined historical CSV"
        )

        self.container = widgets.VBox(
            [
                widgets.HTML("<h3>Discovery & Matching Configuration</h3>"),
                widgets.HBox([self.w_kakao_conc, self.w_comick_conc]),
                widgets.HBox([self.w_timeout, self.w_retries]),
                widgets.HBox([self.w_accept_thresh, self.w_possible_thresh]),
                widgets.HBox([self.w_resume, self.w_refresh_kakao]),
                widgets.HBox([self.w_refresh_comick, self.w_new_only]),
                widgets.HBox([self.w_max_pages, self.w_combined_hist]),
            ]
        )

    def apply_to_config(self) -> AppConfig:
        cfg = self.base_config
        cfg.kakao.pagination_concurrency = int(self.w_kakao_conc.value)
        cfg.comick.search_concurrency = int(self.w_comick_conc.value)
        cfg.kakao.timeout_seconds = float(self.w_timeout.value)
        cfg.comick.timeout_seconds = float(self.w_timeout.value)
        cfg.kakao.max_retries = int(self.w_retries.value)
        cfg.comick.max_retries = int(self.w_retries.value)
        cfg.execution.resume = bool(self.w_resume.value)
        cfg.execution.refresh_kakao_titles = bool(self.w_refresh_kakao.value)
        cfg.execution.refresh_comick = bool(self.w_refresh_comick.value)
        cfg.execution.compare_new_only = bool(self.w_new_only.value)
        cfg.matching.auto_accept_threshold = float(self.w_accept_thresh.value)
        cfg.matching.possible_match_threshold = float(self.w_possible_thresh.value)
        cfg.kakao.max_pages_per_category = int(self.w_max_pages.value) if int(self.w_max_pages.value) > 0 else None
        cfg.execution.export_combined_history = bool(self.w_combined_hist.value)
        return cfg

    def show(self) -> None:
        self._display(self.container)


class ColabProgressTracker:
    """Renders clean live HTML progress inside Google Colab output cells."""

    def __init__(self) -> None:
        import ipywidgets as widgets
        from IPython.display import display

        self._html = widgets.HTML(value="<i>Starting...</i>")
        display(self._html)

    def update(self, m: ProgressMetrics) -> None:
        unit = "titles/s" if "Comick" in m.phase else "pages/s"
        self._html.value = (
            f"<div style='font-family:monospace;padding:10px;border:1px solid #4a90e2;border-radius:6px;'>"
            f"<b>Phase:</b> {m.phase}<br/>"
            f"<b>Categories:</b> {m.categories_completed}/{m.total_categories_selected} | "
            f"<b>Pages:</b> {m.pages_processed:,}/{m.pages_discovered:,}<br/>"
            f"<b>Titles:</b> {m.titles_discovered:,} discovered, {m.unique_titles:,} unique, "
            f"{m.duplicate_titles_removed:,} duplicates removed<br/>"
            f"<b>Comick:</b> {m.titles_comick_processed:,}/{m.titles_awaiting_comick:,} "
            f"(Found: {m.titles_matched:,} | Not Found: {m.titles_not_found:,} | Uncertain: {m.titles_uncertain:,})<br/>"
            f"<b>Requests:</b> {m.requests_completed:,} OK / {m.failed_requests:,} Failed | "
            f"<b>Speed:</b> {m.current_speed_per_sec:.2f} {unit} | <b>ETA:</b> {m.format_eta()}"
            f"</div>"
        )
