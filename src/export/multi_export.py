"""Multi-platform popularity ranking (metric-safe) and UTF-8-SIG CSV/XLSX/JSON exporters."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from src.core.config import AppConfig
from src.core.logger import get_logger
from src.database.models import (
    CategoryIntegrityReport,
    ComickResult,
    CrossPlatformMatch,
    ExecutionRecord,
    METRIC_UNAVAILABLE,
    PlatformAvailabilityReport,
    PlatformCategory,
    PlatformTitle,
    is_higher_better_metric,
)
from src.export.csv_export import _write_csv_utf8_sig, validate_exported_csvs
from src.platforms import PlatformRegistry, get_default_registry

logger = get_logger("export.multi")

MULTI_PLATFORM_COLUMNS = [
    "Platform Rank",
    "Within-Platform Percentile",
    "Platform",
    "Unified Work ID",
    "Also On Platforms",
    "Korean Title",
    "Alternative Titles",
    "Authors",
    "Platform Title ID",
    "Category",
    "Popularity Metric Type",
    "Popularity Raw",
    "Popularity Numeric",
    "Popularity Display",
    "Completed",
    "Title URL",
    "Comick Status",
    "Coverage Detail",
    "Comick Title",
    "Comick URL",
    "Match Confidence",
    "Latest Chapter",
    "Scanlation Groups",
    "Verification Date",
    "Discovery Timestamp",
]

MULTI_UNCERTAIN_COLUMNS = [
    "Platform Rank",
    "Platform",
    "Unified Work ID",
    "Korean Title",
    "Possible Comick Title",
    "Similarity Score",
    "Title URL",
    "Comick URL",
    "Reason for Uncertainty",
    "Category",
    "Popularity Metric Type",
    "Popularity Raw",
    "Popularity Numeric",
    "Platform Title ID",
    "Match Stage",
    "Verification Date",
]

CROSS_PLATFORM_DUP_COLUMNS = [
    "Unified Work ID",
    "Match Status",
    "Similarity Score",
    "Match Reason",
    "Platform A",
    "Title ID A",
    "Title A",
    "Authors A",
    "URL A",
    "Platform B",
    "Title ID B",
    "Title B",
    "Authors B",
    "URL B",
]


def _sort_key_single_platform(t: PlatformTitle) -> tuple[Any, ...]:
    """Sort titles strictly within ONE platform honoring higher-is-better vs rank-based metrics."""
    has_val = t.popularity_numeric is not None and t.popularity_metric_type != METRIC_UNAVAILABLE
    if not has_val:
        return (2, 0.0, t.platform_title_id)
    higher_better = is_higher_better_metric(t.popularity_metric_type)
    # Count metrics (tier 0) sort before rank-only fallbacks (tier 1) if mixed within the same platform
    # (e.g. Naver Webtoon titles where favoriteCount succeeded vs rank-only fallback)
    tier = 0 if higher_better else 1
    metric_val = -float(t.popularity_numeric) if higher_better else float(t.popularity_numeric)
    return (tier, metric_val, t.platform_title_id)


def rank_within_each_platform(titles: list[PlatformTitle]) -> dict[str, list[PlatformTitle]]:
    """Compute platform-specific ranks & within-platform normalized percentiles without mixing metrics."""
    by_plat: dict[str, list[PlatformTitle]] = {}
    for t in titles:
        by_plat.setdefault(t.platform, []).append(t)

    ranked_by_plat: dict[str, list[PlatformTitle]] = {}
    for plat, plist in by_plat.items():
        # Deduplicate by platform_title_id preserving category labels
        dedup: dict[str, PlatformTitle] = {}
        for t in plist:
            if t.platform_title_id not in dedup:
                dedup[t.platform_title_id] = t
            else:
                ex = dedup[t.platform_title_id]
                for cid in t.category_ids:
                    if cid not in ex.category_ids:
                        ex.category_ids.append(cid)
                for lab in t.category_labels:
                    if lab not in ex.category_labels:
                        ex.category_labels.append(lab)

        ordered = sorted(dedup.values(), key=_sort_key_single_platform)
        valid_count = sum(
            1 for x in ordered if x.popularity_numeric is not None and x.popularity_metric_type != METRIC_UNAVAILABLE
        )
        for idx, t in enumerate(ordered, start=1):
            t.platform_rank = idx
            if t.popularity_numeric is not None and t.popularity_metric_type != METRIC_UNAVAILABLE:
                if valid_count <= 1:
                    t.platform_percentile = 100.0
                else:
                    t.platform_percentile = round(100.0 * (1.0 - (idx - 1) / (valid_count - 1)), 2)
            else:
                t.platform_percentile = None
        ranked_by_plat[plat] = ordered

    return ranked_by_plat


def _format_num(val: Optional[float]) -> Any:
    if val is None:
        return ""
    return int(val) if float(val).is_integer() else round(val, 3)


def _build_row(
    t: PlatformTitle,
    res: Optional[ComickResult],
    also_on_map: dict[str, list[str]],
) -> dict[str, Any]:
    cat_disp = " | ".join(t.category_labels) if t.category_labels else (t.category_name or t.category_id)
    other_plats = [p for p in (also_on_map.get(t.work_id or "") or []) if p != t.platform]

    alts: list[str] = []
    for a in t.alternative_titles:
        if a and a != t.korean_title and a not in alts:
            alts.append(a)
    if res and res.comick_alt_titles:
        for a in res.comick_alt_titles:
            if a and a != t.korean_title and a not in alts:
                alts.append(a)

    return {
        "Platform Rank": t.platform_rank if t.platform_rank is not None else "",
        "Within-Platform Percentile": t.platform_percentile if t.platform_percentile is not None else "",
        "Platform": t.platform,
        "Unified Work ID": t.work_id or "",
        "Also On Platforms": ", ".join(other_plats),
        "Korean Title": t.korean_title,
        "Alternative Titles": " | ".join(alts[:15]),
        "Authors": t.authors,
        "Platform Title ID": t.platform_title_id,
        "Category": cat_disp,
        "Popularity Metric Type": t.popularity_metric_type,
        "Popularity Raw": t.popularity_raw if t.popularity_raw is not None else "",
        "Popularity Numeric": _format_num(t.popularity_numeric),
        "Popularity Display": t.popularity_display if t.popularity_display is not None else (t.popularity_raw or ""),
        "Completed": "" if t.is_completed is None else ("Yes" if t.is_completed else "No"),
        "Title URL": t.title_url,
        "Comick Status": res.comick_status_bucket if res else "Not Checked",
        "Coverage Detail": res.match_status if res else "Not Checked",
        "Comick Title": (res.comick_title or "") if res else "",
        "Comick URL": (res.comick_url or "") if res else "",
        "Match Confidence": round(res.match_score, 2) if res else "",
        "Latest Chapter": (res.latest_chapter or "") if res else "",
        "Scanlation Groups": (", ".join(res.scanlation_groups)) if (res and res.scanlation_groups) else "",
        "Verification Date": (res.verification_timestamp or "") if res else "",
        "Discovery Timestamp": t.discovery_timestamp,
    }


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return path


def generate_multi_platform_reports(
    output_dir: Path,
    *,
    execution: ExecutionRecord,
    config: AppConfig,
    enabled_platforms: list[str],
    selected_categories_by_platform: dict[str, list[PlatformCategory]],
    excluded_categories_by_platform: dict[str, list[str]],
    titles: list[PlatformTitle],
    comick_map: dict[str, ComickResult],
    availability_reports: dict[str, PlatformAvailabilityReport],
    category_integrity: list[CategoryIntegrityReport],
    cross_platform_matches: list[CrossPlatformMatch],
    registry: Optional[PlatformRegistry] = None,
    resumed: bool = False,
    metrics_snapshot: Optional[dict[str, Any]] = None,
    extra_integrity_notes: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Export all per-platform and combined CSV/XLSX/JSON reports preserving metric integrity."""
    reg = registry or get_default_registry()
    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. Compute within-platform popularity rankings & percentiles (never mixing incompatible metrics!)
    ranked_by_platform = rank_within_each_platform(titles)

    # Map work_id -> list of platforms where that work appears
    also_on_map: dict[str, list[str]] = {}
    for plat_list in ranked_by_platform.values():
        for t in plat_list:
            if t.work_id:
                plats = also_on_map.setdefault(t.work_id, [])
                if t.platform not in plats:
                    plats.append(t.platform)

    # 2. Build per-platform rows (ONLY for enabled sources!) and combined rows
    per_platform_rows: dict[str, list[dict[str, Any]]] = {}
    all_rows: list[dict[str, Any]] = []
    found_rows: list[dict[str, Any]] = []
    not_found_rows: list[dict[str, Any]] = []
    uncertain_rows: list[dict[str, Any]] = []

    for plat in enabled_platforms:
        plist = ranked_by_platform.get(plat, [])
        p_rows: list[dict[str, Any]] = []
        for t in plist:
            res = comick_map.get(t.global_key)
            row = _build_row(t, res, also_on_map)
            p_rows.append(row)
            all_rows.append(row)

            if res is not None:
                if res.comick_status_bucket == "Found":
                    found_rows.append(row)
                elif res.comick_status_bucket == "Not Found":
                    not_found_rows.append(row)
                elif res.comick_status_bucket == "Uncertain":
                    uncertain_rows.append(
                        {
                            "Platform Rank": t.platform_rank if t.platform_rank is not None else "",
                            "Platform": t.platform,
                            "Unified Work ID": t.work_id or "",
                            "Korean Title": t.korean_title,
                            "Possible Comick Title": res.comick_title or "",
                            "Similarity Score": round(res.match_score, 2),
                            "Title URL": t.title_url,
                            "Comick URL": res.comick_url or "",
                            "Reason for Uncertainty": res.uncertainty_reason or "Below auto-accept threshold",
                            "Category": row["Category"],
                            "Popularity Metric Type": t.popularity_metric_type,
                            "Popularity Raw": row["Popularity Raw"],
                            "Popularity Numeric": row["Popularity Numeric"],
                            "Platform Title ID": t.platform_title_id,
                            "Match Stage": res.match_stage,
                            "Verification Date": row["Verification Date"],
                        }
                    )
        per_platform_rows[plat] = p_rows

    # Order combined discovery lists by Within-Platform Percentile DESC (missing at bottom), then platform & rank
    # so top works from EVERY platform bubble up fairly without pretending incompatible metrics are equal!
    def _combined_sort_key(r: dict[str, Any]) -> tuple[Any, ...]:
        pct = r.get("Within-Platform Percentile")
        has_pct = isinstance(pct, (int, float))
        prank = r.get("Platform Rank")
        prank_num = int(prank) if isinstance(prank, int) else 999_999
        return (not has_pct, -(float(pct) if has_pct else 0.0), prank_num, r.get("Platform", ""))

    all_rows_sorted = sorted(all_rows, key=_combined_sort_key)
    found_rows_sorted = sorted(found_rows, key=_combined_sort_key)
    not_found_rows_sorted = sorted(not_found_rows, key=_combined_sort_key)

    dup_rows = [
        {
            "Unified Work ID": m.work_id,
            "Match Status": m.match_status,
            "Similarity Score": round(m.similarity_score, 2),
            "Match Reason": m.match_reason,
            "Platform A": m.platform_a,
            "Title ID A": m.title_id_a,
            "Title A": m.title_a,
            "Authors A": m.authors_a,
            "URL A": m.url_a,
            "Platform B": m.platform_b,
            "Title ID B": m.title_id_b,
            "Title B": m.title_b,
            "Authors B": m.authors_b,
            "URL B": m.url_b,
        }
        for m in cross_platform_matches
    ]

    # 3. Write all required UTF-8-SIG CSV files
    export_paths: dict[str, Path] = {
        "all_platform_titles": _write_csv_utf8_sig(
            output_dir / "all_platform_titles.csv", MULTI_PLATFORM_COLUMNS, all_rows_sorted
        ),
        "not_found_on_comick": _write_csv_utf8_sig(
            output_dir / "not_found_on_comick.csv", MULTI_PLATFORM_COLUMNS, not_found_rows_sorted
        ),
        "comick_found": _write_csv_utf8_sig(
            output_dir / "comick_found.csv", MULTI_PLATFORM_COLUMNS, found_rows_sorted
        ),
        "uncertain_matches": _write_csv_utf8_sig(
            output_dir / "uncertain_matches.csv", MULTI_UNCERTAIN_COLUMNS, uncertain_rows
        ),
        "cross_platform_duplicates": _write_csv_utf8_sig(
            output_dir / "cross_platform_duplicates.csv", CROSS_PLATFORM_DUP_COLUMNS, dup_rows
        ),
    }

    # Write ONLY per-platform CSVs for enabled sources!
    for plat in enabled_platforms:
        fname = reg.report_filename_for(plat)
        export_paths[f"platform_{plat}"] = _write_csv_utf8_sig(
            output_dir / fname, MULTI_PLATFORM_COLUMNS, per_platform_rows.get(plat, [])
        )

    # Optional multi-sheet Excel workbook
    if config.execution.export_excel:
        xlsx_path = output_dir / "complete_ranked_results.xlsx"
        try:
            with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
                pd.DataFrame(not_found_rows_sorted, columns=MULTI_PLATFORM_COLUMNS).to_excel(
                    writer, sheet_name="Not Found on Comick", index=False
                )
                pd.DataFrame(all_rows_sorted, columns=MULTI_PLATFORM_COLUMNS).to_excel(
                    writer, sheet_name="All Platform Titles", index=False
                )
                pd.DataFrame(found_rows_sorted, columns=MULTI_PLATFORM_COLUMNS).to_excel(
                    writer, sheet_name="Found on Comick", index=False
                )
                pd.DataFrame(uncertain_rows, columns=MULTI_UNCERTAIN_COLUMNS).to_excel(
                    writer, sheet_name="Uncertain Matches", index=False
                )
                pd.DataFrame(dup_rows, columns=CROSS_PLATFORM_DUP_COLUMNS).to_excel(
                    writer, sheet_name="Cross-Platform Dupes", index=False
                )
                for plat in enabled_platforms:
                    sheet_title = plat[:31]
                    pd.DataFrame(per_platform_rows.get(plat, []), columns=MULTI_PLATFORM_COLUMNS).to_excel(
                        writer, sheet_name=sheet_title, index=False
                    )
            export_paths["excel_workbook"] = xlsx_path
        except Exception as exc:
            logger.warning(f"Excel (.xlsx) export skipped due to error: {exc}")

    validation = validate_exported_csvs(export_paths)

    # 4. Write metadata & availability reports
    exec_info_path = _write_json(
        output_dir / "execution_info.json",
        {
            "execution_id": execution.execution_id,
            "start_time": execution.start_time,
            "end_time": execution.end_time,
            "status": execution.status,
            "resumed": resumed,
            "enabled_platforms": enabled_platforms,
            "output_dir": str(output_dir),
            "config_snapshot": config.to_dict(),
        },
    )
    selected_cat_path = _write_json(
        output_dir / "selected_categories.json",
        {
            "enabled_platforms": enabled_platforms,
            "by_platform": {
                plat: {
                    "selected_categories": [
                        {
                            "category_id": c.category_id,
                            "qualified_id": c.qualified_id,
                            "category_name": c.category_name,
                            "category_name_en": c.category_name_en,
                            "total_count_estimate": c.total_count_estimate,
                        }
                        for c in selected_categories_by_platform.get(plat, [])
                    ],
                    "excluded_category_ids": excluded_categories_by_platform.get(plat, []),
                }
                for plat in enabled_platforms
            },
        },
    )
    availability_path = _write_json(
        output_dir / "platform_availability_report.json",
        {
            "generated_at": config.now().isoformat(),
            "platforms": {pid: rep.to_dict() for pid, rep in availability_reports.items()},
        },
    )

    # 5. Compute multi-platform summary & integrity diagnostics
    per_platform_summary: dict[str, dict[str, Any]] = {}
    for plat in enabled_platforms:
        p_titles = ranked_by_platform.get(plat, [])
        p_avail = availability_reports.get(plat)
        per_platform_summary[plat] = {
            "status": p_avail.status if p_avail else "unknown",
            "accessible": p_avail.accessible if p_avail else False,
            "popularity_metric_type": p_avail.popularity_metric_type if p_avail else METRIC_UNAVAILABLE,
            "titles_count": len(p_titles),
            "found_on_comick": sum(
                1 for t in p_titles if (r := comick_map.get(t.global_key)) and r.comick_status_bucket == "Found"
            ),
            "not_found_on_comick": sum(
                1 for t in p_titles if (r := comick_map.get(t.global_key)) and r.comick_status_bucket == "Not Found"
            ),
            "uncertain_matches": sum(
                1 for t in p_titles if (r := comick_map.get(t.global_key)) and r.comick_status_bucket == "Uncertain"
            ),
            "missing_popularity": sum(1 for t in p_titles if t.popularity_numeric is None),
        }

    unique_work_ids = {t.work_id for plist in ranked_by_platform.values() for t in plist if t.work_id}
    confirmed_dupes = sum(1 for m in cross_platform_matches if m.match_status == "Confirmed")
    uncertain_dupes = sum(1 for m in cross_platform_matches if m.match_status == "Uncertain")
    comick_errors = sum(1 for r in comick_map.values() if r.comick_status_bucket == "Error")

    warnings: list[str] = []
    for pid, rep in availability_reports.items():
        if rep.status in ("unavailable", "failed"):
            warnings.append(f"Platform '{pid}' was {rep.status}: {'; '.join(rep.errors[:2])}")
    for rep in category_integrity:
        warnings.extend(rep.warnings)
    if comick_errors:
        warnings.append(f"{comick_errors} listings failed Comick search due to API/network errors.")
    if not validation["valid"]:
        warnings.append("CSV post-export validation detected formatting issues.")

    summary = {
        "execution_id": execution.execution_id,
        "generated_at": config.now().isoformat(),
        "output_dir": str(output_dir),
        "enabled_platforms": enabled_platforms,
        "totals": {
            "total_platform_listings": len(all_rows),
            "unique_unified_works": len(unique_work_ids) or len(all_rows),
            "cross_platform_confirmed_duplicates": confirmed_dupes,
            "cross_platform_uncertain_duplicates": uncertain_dupes,
            "found_on_comick": len(found_rows),
            "not_found_on_comick": len(not_found_rows),
            "uncertain_matches": len(uncertain_rows),
            "comick_errors": comick_errors,
            "missing_popularity_metrics": sum(
                1 for plist in ranked_by_platform.values() for t in plist if t.popularity_numeric is None
            ),
        },
        "by_platform": per_platform_summary,
        "platform_availability": {pid: rep.to_dict() for pid, rep in availability_reports.items()},
        "top_not_found_on_comick": not_found_rows_sorted[:15],
        "integrity_report": {
            "status": "ok" if not warnings else "warnings",
            "warnings": warnings,
            "notes": list(extra_integrity_notes or []),
            "categories": [r.to_dict() for r in category_integrity],
        },
        "validation": validation,
        "metrics": metrics_snapshot or {},
        "files": {
            **{k: str(v) for k, v in export_paths.items()},
            "execution_info": str(exec_info_path),
            "selected_categories": str(selected_cat_path),
            "platform_availability_report": str(availability_path),
        },
    }
    summary_path = _write_json(output_dir / "summary.json", summary)
    summary["files"]["summary"] = str(summary_path)
    return summary
