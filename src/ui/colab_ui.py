"""Google Colab helpers & multi-platform ipywidgets UI (optional; core has zero Colab dependency)."""

from __future__ import annotations

import platform
import shutil
import sys
from pathlib import Path
from typing import Any

from src.core.config import AppConfig
from src.core.progress import ProgressMetrics
from src.database.models import Category, PlatformAvailabilityReport, PlatformCategory
from src.kakao.categories import resolve_category_selection
from src.platforms.base import resolve_platform_category_selection


def check_environment_readiness(project_drive_dir: str | Path) -> dict[str, Any]:
    """Verify Python version, required libraries, Drive accessibility, and available disk space."""
    base = Path(project_drive_dir).expanduser().resolve()
    for d in (base / "database", base / "logs", base / "executions"):
        d.mkdir(parents=True, exist_ok=True)

    probe_file = base / "logs" / ".write_test"
    probe_file.write_text("ok", encoding="utf-8")
    probe_file.unlink(missing_ok=True)

    usage = shutil.disk_usage(base)
    modules_ok: dict[str, bool] = {}
    for mod in ("httpx", "bs4", "lxml", "rapidfuzz", "pandas", "openpyxl", "yaml", "aiosqlite", "rich", "tenacity"):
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
        "disk_free_gb": round(usage.free / (1024**3), 2),
        "disk_total_gb": round(usage.total / (1024**3), 2),
        "libraries": modules_ok,
        "all_libraries_ready": all(modules_ok.values()),
    }


class MultiPlatformSelectorWidget:
    """Interactive Colab widget organized by platform with independent enable, include, and exclude controls."""

    def __init__(
        self,
        categories_by_platform: dict[str, list[PlatformCategory]],
        availability_by_platform: dict[str, PlatformAvailabilityReport],
    ) -> None:
        import ipywidgets as widgets
        from IPython.display import display

        self._display = display
        self.categories_by_platform = categories_by_platform
        self.availability_by_platform = availability_by_platform
        self.confirmed = False

        self._platform_checks: dict[str, Any] = {}
        self._include_checks: dict[str, dict[str, Any]] = {}
        self._exclude_checks: dict[str, dict[str, Any]] = {}

        # Platform master toggles with live availability status
        plat_toggle_rows = []
        platform_panels = []
        platform_titles = []

        for pid, cats in categories_by_platform.items():
            avail = availability_by_platform.get(pid)
            accessible = avail.accessible if avail else bool(cats)
            status_lbl = (avail.status.upper() if avail else "OK")
            metric_lbl = avail.popularity_metric_type if avail else "unavailable"
            disp_name = avail.display_name if avail else pid

            p_cb = widgets.Checkbox(
                value=accessible and bool(cats),
                description=f"{disp_name} [{status_lbl} | metric: {metric_lbl} | {len(cats)} cats]",
                indent=False,
                layout=widgets.Layout(width="auto"),
            )
            p_cb.observe(self._on_change, names="value")
            self._platform_checks[pid] = p_cb
            plat_toggle_rows.append(p_cb)

            self._include_checks[pid] = {}
            self._exclude_checks[pid] = {}

            leaf_cats = [c for c in cats if not c.is_root] or cats
            inc_items = []
            exc_items = []
            for idx, c in enumerate(leaf_cats):
                # Sensible default: select first genre or webtoon genres so user can quickly review/edit
                default_checked = accessible and (idx < 2)
                cb_i = widgets.Checkbox(
                    value=default_checked,
                    description=f"[{c.category_id}] {c.display_label}",
                    indent=False,
                    layout=widgets.Layout(width="auto"),
                )
                cb_i.observe(self._on_change, names="value")
                self._include_checks[pid][c.category_id] = cb_i
                inc_items.append(cb_i)

                cb_e = widgets.Checkbox(
                    value=False,
                    description=f"Exclude [{c.category_id}] {c.category_name}",
                    indent=False,
                    layout=widgets.Layout(width="auto"),
                )
                cb_e.observe(self._on_change, names="value")
                self._exclude_checks[pid][c.category_id] = cb_e
                exc_items.append(cb_e)

            btn_p_all = widgets.Button(description=f"Select All {pid}", button_style="info")
            btn_p_clr = widgets.Button(description=f"Clear {pid}", button_style="warning")
            btn_p_all.on_click(lambda _b, _p=pid: self._set_platform_all(_p, True))
            btn_p_clr.on_click(lambda _b, _p=pid: self._set_platform_all(_p, False))

            exc_acc = widgets.Accordion(children=[widgets.VBox(exc_items)])
            exc_acc.set_title(0, f"Exclude Categories in {pid} (Optional)")
            exc_acc.selected_index = None

            note_html = ""
            if avail and (avail.errors or avail.technical_limitations):
                note_txt = "; ".join((avail.errors + avail.technical_limitations)[:2])
                note_html = f"<div style='color:#666;font-size:12px;margin-bottom:6px;'>Note: {note_txt}</div>"

            panel = widgets.VBox(
                [
                    widgets.HTML(note_html),
                    widgets.HBox([btn_p_all, btn_p_clr]),
                    widgets.VBox(inc_items) if inc_items else widgets.HTML("<i>No categories accessible on this platform.</i>"),
                    exc_acc,
                ]
            )
            platform_panels.append(panel)
            platform_titles.append(f"{pid} ({len(leaf_cats)})")

        btn_all_plats = widgets.Button(description="Select All Categories (All Platforms)", button_style="primary")
        btn_clear_all = widgets.Button(description="Clear All", button_style="warning")
        btn_confirm = widgets.Button(description="Confirm Multi-Platform Selection", button_style="success")
        btn_all_plats.on_click(self._on_select_all_global)
        btn_clear_all.on_click(self._on_clear_all_global)
        btn_confirm.on_click(self._on_confirm)

        tabs = widgets.Tab(children=platform_panels)
        for i, t in enumerate(platform_titles):
            tabs.set_title(i, t)

        self._summary_html = widgets.HTML()
        self.container = widgets.VBox(
            [
                widgets.HTML("<h3>Multi-Platform Korean Comics & Webtoon Selector (Live Discovered)</h3>"),
                widgets.HTML("<b>1. Enable / Disable Platforms:</b>"),
                widgets.VBox(plat_toggle_rows),
                widgets.HBox([btn_all_plats, btn_clear_all, btn_confirm]),
                widgets.HTML("<b>2. Select & Exclude Categories Per Platform:</b>"),
                tabs,
                self._summary_html,
            ]
        )
        self._sync_summary()

    def _set_platform_all(self, pid: str, val: bool) -> None:
        for cb in self._include_checks.get(pid, {}).values():
            cb.value = val
        if not val:
            for cb in self._exclude_checks.get(pid, {}).values():
                cb.value = False
        self._sync_summary()

    def _on_select_all_global(self, _btn: Any) -> None:
        for pid, p_cb in self._platform_checks.items():
            if p_cb.value:
                self._set_platform_all(pid, True)
        self._sync_summary()

    def _on_clear_all_global(self, _btn: Any) -> None:
        for pid in self._include_checks:
            self._set_platform_all(pid, False)
        self.confirmed = False
        self._sync_summary()

    def _on_confirm(self, _btn: Any) -> None:
        self.confirmed = True
        self._sync_summary()

    def _on_change(self, _change: Any) -> None:
        self.confirmed = False
        self._sync_summary()

    def get_resolved_selection(
        self,
    ) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]]]:
        """Return `(enabled_platforms, include_by_platform, exclude_by_platform)`."""
        enabled = [pid for pid, cb in self._platform_checks.items() if cb.value]
        inc_map: dict[str, list[str]] = {}
        exc_map: dict[str, list[str]] = {}
        for pid in enabled:
            inc_map[pid] = [cid for cid, cb in self._include_checks.get(pid, {}).items() if cb.value]
            exc_map[pid] = [cid for cid, cb in self._exclude_checks.get(pid, {}).items() if cb.value]
        return enabled, inc_map, exc_map

    def _sync_summary(self) -> None:
        enabled, inc_map, exc_map = self.get_resolved_selection()
        lines = []
        total_cats = 0
        for pid in enabled:
            res, norm_exc = resolve_platform_category_selection(
                self.categories_by_platform.get(pid, []),
                include_ids=inc_map.get(pid, []),
                exclude_ids=exc_map.get(pid, []),
            )
            total_cats += len(res)
            lines.append(f"<b>{pid}:</b> {len(res)} selected, {len(norm_exc)} excluded")
        badge = "<span style='color:green;font-weight:bold;'>CONFIRMED</span>" if self.confirmed else "<span style='color:#666;'>Ready</span>"
        self._summary_html.value = (
            f"<div style='padding:10px;border:1px solid #ccc;border-radius:6px;margin-top:8px;'>"
            f"<b>Enabled Platforms:</b> {len(enabled)} | <b>Total Selected Categories:</b> {total_cats} | <b>Status:</b> {badge}<br/>"
            f"{' &nbsp;|&nbsp; '.join(lines) or 'None selected'}"
            f"</div>"
        )

    def show(self) -> None:
        self._display(self.container)


class DiscoveryConfigWidget:
    """Interactive ipywidgets panel for Cell 3 multi-platform discovery & matching configuration."""

    def __init__(self, config: AppConfig) -> None:
        import ipywidgets as widgets
        from IPython.display import display

        self._display = display
        self.base_config = config

        self.w_plat_conc: dict[str, Any] = {}
        plat_sliders = []
        for pid, pcfg in config.platforms.items():
            sl = widgets.IntSlider(
                value=pcfg.concurrency,
                min=1,
                max=10,
                description=f"{pid[:12]}:",
                layout=widgets.Layout(width="300px"),
            )
            self.w_plat_conc[pid] = sl
            plat_sliders.append(sl)

        self.w_comick_conc = widgets.IntSlider(value=config.comick.search_concurrency, min=1, max=8, description="Comick Conc:")
        self.w_timeout = widgets.FloatSlider(value=config.kakao.timeout_seconds, min=5.0, max=60.0, step=5.0, description="Timeout (s):")
        self.w_retries = widgets.IntSlider(value=config.kakao.max_retries, min=1, max=8, description="Retries:")
        self.w_resume = widgets.Checkbox(value=config.execution.resume, description="Resume interrupted run")
        self.w_naver_favs = widgets.Checkbox(
            value=config.get_platform_config("naver_webtoon").fetch_details,
            description="Naver Webtoon: fetch exact favoriteCount (관심수)",
        )
        self.w_refresh_comick = widgets.Checkbox(
            value=config.execution.refresh_comick, description="Recheck ALL works on Comick (ignore cache)"
        )
        self.w_accept_thresh = widgets.FloatSlider(value=config.matching.auto_accept_threshold, min=75.0, max=100.0, step=1.0, description="Found >= %:")
        self.w_possible_thresh = widgets.FloatSlider(value=config.matching.possible_match_threshold, min=50.0, max=90.0, step=1.0, description="Uncertain >= %:")
        self.w_max_pages = widgets.IntText(value=0, description="Max pages/cat (0=ALL):")

        self.container = widgets.VBox(
            [
                widgets.HTML("<h3>Per-Platform Concurrency & Matching Configuration</h3>"),
                widgets.HBox(plat_sliders[:3]),
                widgets.HBox(plat_sliders[3:]),
                widgets.HBox([self.w_comick_conc, self.w_timeout, self.w_retries]),
                widgets.HBox([self.w_accept_thresh, self.w_possible_thresh, self.w_max_pages]),
                widgets.HBox([self.w_resume, self.w_naver_favs, self.w_refresh_comick]),
            ]
        )

    def apply_to_config(self) -> AppConfig:
        cfg = self.base_config
        max_p = int(self.w_max_pages.value) if int(self.w_max_pages.value) > 0 else None
        for pid, sl in self.w_plat_conc.items():
            pcfg = cfg.get_platform_config(pid)
            pcfg.concurrency = int(sl.value)
            pcfg.timeout_seconds = float(self.w_timeout.value)
            pcfg.max_retries = int(self.w_retries.value)
            pcfg.max_pages_per_category = max_p
        cfg.get_platform_config("naver_webtoon").fetch_details = bool(self.w_naver_favs.value)
        cfg.kakao.pagination_concurrency = cfg.get_platform_config("kakao_page").concurrency
        cfg.kakao.max_pages_per_category = max_p
        cfg.comick.search_concurrency = int(self.w_comick_conc.value)
        cfg.comick.timeout_seconds = float(self.w_timeout.value)
        cfg.comick.max_retries = int(self.w_retries.value)
        cfg.execution.resume = bool(self.w_resume.value)
        cfg.execution.refresh_comick = bool(self.w_refresh_comick.value)
        cfg.matching.auto_accept_threshold = float(self.w_accept_thresh.value)
        cfg.matching.possible_match_threshold = float(self.w_possible_thresh.value)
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
        unit = "works/s" if "Comick" in m.phase else "pages/s"
        self._html.value = (
            f"<div style='font-family:monospace;padding:10px;border:1px solid #4a90e2;border-radius:6px;'>"
            f"<b>Phase:</b> {m.phase}<br/>"
            f"<b>Categories:</b> {m.categories_completed}/{m.total_categories_selected} | "
            f"<b>Pages Processed:</b> {m.pages_processed:,}<br/>"
            f"<b>Titles Discovered:</b> {m.titles_discovered:,} | <b>Unique Unified Works:</b> {m.unique_titles:,}<br/>"
            f"<b>Comick:</b> {m.titles_comick_processed:,}/{m.titles_awaiting_comick:,} "
            f"(Found: {m.titles_matched:,} | Not Found: {m.titles_not_found:,} | Uncertain: {m.titles_uncertain:,})<br/>"
            f"<b>Requests:</b> {m.requests_completed:,} OK / {m.failed_requests:,} Failed | "
            f"<b>Speed:</b> {m.current_speed_per_sec:.2f} {unit} | <b>ETA:</b> {m.format_eta()}"
            f"</div>"
        )


# Legacy single-platform KakaoPage widget preserved for backward compatibility
class CategorySelectorWidget:
    def __init__(self, all_categories: list[Category]) -> None:
        plat_cats = [c.to_platform_category("kakao_page") for c in all_categories]
        avail = PlatformAvailabilityReport(
            platform="kakao_page",
            display_name="KakaoPage",
            accessible=True,
            status="ok",
            categories_discovered=len(plat_cats),
        )
        self._all = all_categories
        self._inner = MultiPlatformSelectorWidget({"kakao_page": plat_cats}, {"kakao_page": avail})

    def get_resolved_selection(self) -> tuple[list[Category], list[str]]:
        _, inc_map, exc_map = self._inner.get_resolved_selection()
        return resolve_category_selection(
            self._all,
            include_ids=inc_map.get("kakao_page", []),
            exclude_ids=exc_map.get("kakao_page", []),
        )

    def show(self) -> None:
        self._inner.show()
