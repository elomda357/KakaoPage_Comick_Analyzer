"""Execution metadata, JSON summary statistics, integrity reporting, and combined historical exports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from src.core.config import AppConfig
from src.database.models import (
    Category,
    CategoryIntegrityReport,
    ComickResult,
    ExecutionRecord,
    KakaoTitle,
)
from src.export.csv_export import (
    COMPLETE_COLUMNS,
    build_report_rows,
    export_csv_reports,
    sort_titles_by_popularity,
    validate_exported_csvs,
    _write_csv_utf8_sig,
)


def _write_json(path: Path, payload: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    return path


def write_execution_metadata(
    output_dir: Path,
    *,
    execution: ExecutionRecord,
    config: AppConfig,
    selected_categories: list[Category],
    excluded_category_ids: list[str],
    resumed: bool,
) -> dict[str, Path]:
    """Write execution_info.json and selected_categories.json into the execution folder."""
    exec_info = {
        "execution_id": execution.execution_id,
        "start_time": execution.start_time,
        "end_time": execution.end_time,
        "status": execution.status,
        "resumed": resumed,
        "output_dir": str(output_dir),
        "project": config.project.name,
        "timezone": config.project.timezone,
        "config_snapshot": config.to_dict(),
    }
    selected_payload = {
        "selected_count": len(selected_categories),
        "excluded_count": len(excluded_category_ids),
        "selected_categories": [
            {
                "category_id": c.category_id,
                "category_uid": c.category_uid,
                "subcategory_uid": c.subcategory_uid,
                "screen_uid": c.screen_uid,
                "category_name": c.category_name,
                "category_name_en": c.category_name_en,
                "parent_category_id": c.parent_category_id,
                "total_count_estimate": c.total_count_estimate,
            }
            for c in selected_categories
        ],
        "excluded_category_ids": excluded_category_ids,
    }
    return {
        "execution_info": _write_json(output_dir / "execution_info.json", exec_info),
        "selected_categories": _write_json(output_dir / "selected_categories.json", selected_payload),
    }


def generate_full_execution_reports(
    output_dir: Path,
    *,
    execution: ExecutionRecord,
    config: AppConfig,
    selected_categories: list[Category],
    excluded_category_ids: list[str],
    titles: list[KakaoTitle],
    comick_map: dict[str, ComickResult],
    category_integrity: list[CategoryIntegrityReport],
    resumed: bool = False,
    total_raw_discovered: Optional[int] = None,
    duplicates_removed: Optional[int] = None,
    metrics_snapshot: Optional[dict[str, Any]] = None,
    extra_integrity_notes: Optional[list[str]] = None,
) -> dict[str, Any]:
    """Export all CSVs, Excel workbook, JSON metadata, integrity summary, and return summary dict."""
    meta_paths = write_execution_metadata(
        output_dir,
        execution=execution,
        config=config,
        selected_categories=selected_categories,
        excluded_category_ids=excluded_category_ids,
        resumed=resumed,
    )

    ranked_titles = sort_titles_by_popularity(titles)
    export_paths = export_csv_reports(
        output_dir,
        ranked_titles,
        comick_map,
        export_excel=config.execution.export_excel,
    )
    validation = validate_exported_csvs(export_paths)

    # Compute rich coverage & quality stats
    found_count = 0
    found_with_chapters = 0
    found_incomplete = 0
    found_no_chapters = 0
    not_found_count = 0
    uncertain_count = 0
    error_count = 0
    not_checked_count = 0
    missing_views_count = sum(1 for t in ranked_titles if t.view_count is None)

    for t in ranked_titles:
        r = comick_map.get(t.kakao_id)
        if r is None:
            not_checked_count += 1
        elif r.comick_status_bucket == "Found":
            found_count += 1
            if r.match_status == "Found - Chapters Available":
                found_with_chapters += 1
            elif r.match_status == "Found - Incomplete Coverage":
                found_incomplete += 1
            elif r.match_status == "Found - No Chapters Available":
                found_no_chapters += 1
        elif r.comick_status_bucket == "Not Found":
            not_found_count += 1
        elif r.comick_status_bucket == "Uncertain":
            uncertain_count += 1
        else:
            error_count += 1

    # Highest-ranked titles overall and highest-ranked Not Found on Comick
    top_overall = [
        {
            "rank": i,
            "korean_title": t.korean_title,
            "kakao_id": t.kakao_id,
            "views_numeric": t.view_count,
            "views_raw": t.view_count_raw,
            "comick_status": comick_map[t.kakao_id].comick_status_bucket if t.kakao_id in comick_map else "Not Checked",
            "kakao_url": t.kakao_url,
        }
        for i, t in enumerate(ranked_titles[:10], start=1)
    ]

    top_not_found = []
    for t in ranked_titles:
        r = comick_map.get(t.kakao_id)
        if r and r.comick_status_bucket == "Not Found":
            top_not_found.append(
                {
                    "rank": len(top_not_found) + 1,
                    "korean_title": t.korean_title,
                    "kakao_id": t.kakao_id,
                    "views_numeric": t.view_count,
                    "views_raw": t.view_count_raw,
                    "category": " | ".join(t.category_labels) if t.category_labels else t.category_name,
                    "kakao_url": t.kakao_url,
                }
            )
            if len(top_not_found) >= 10:
                break

    integrity_warnings: list[str] = []
    for rep in category_integrity:
        integrity_warnings.extend(rep.warnings)
        if rep.failed_pages:
            integrity_warnings.append(
                f"Category {rep.category_name} ({rep.category_id}) had {len(rep.failed_pages)} failed pages: {rep.failed_pages}"
            )
    if error_count > 0:
        integrity_warnings.append(
            f"{error_count} titles failed Comick verification due to API/network errors (not classified as Not Found)."
        )
    if not validation["valid"]:
        integrity_warnings.append("CSV post-export validation reported issues; check summary.validation.")

    integrity_notes = list(extra_integrity_notes or [])

    summary = {
        "execution_id": execution.execution_id,
        "generated_at": config.now().isoformat(),
        "output_dir": str(output_dir),
        "totals": {
            "total_discovered_raw": total_raw_discovered if total_raw_discovered is not None else len(titles),
            "total_unique_titles": len(ranked_titles),
            "duplicates_removed": duplicates_removed if duplicates_removed is not None else max(0, len(titles) - len(ranked_titles)),
            "found_on_comick": found_count,
            "found_chapters_available": found_with_chapters,
            "found_incomplete_coverage": found_incomplete,
            "found_no_chapters": found_no_chapters,
            "not_found_on_comick": not_found_count,
            "uncertain_matches": uncertain_count,
            "comick_errors": error_count,
            "not_checked": not_checked_count,
            "missing_view_counts": missing_views_count,
        },
        "top_ranked_overall": top_overall,
        "top_not_found_on_comick": top_not_found,
        "integrity_report": {
            "status": "ok" if not integrity_warnings else "warnings",
            "warnings": integrity_warnings,
            "notes": integrity_notes,
            "categories": [r.to_dict() for r in category_integrity],
        },
        "validation": validation,
        "metrics": metrics_snapshot or {},
        "files": {k: str(v) for k, v in {**meta_paths, **export_paths}.items()},
    }

    summary_path = _write_json(output_dir / "summary.json", summary)
    summary["files"]["summary"] = str(summary_path)
    return summary


def export_combined_historical_dataset(
    base_outputs_dir: Path,
    all_titles: list[KakaoTitle],
    all_comick_map: dict[str, ComickResult],
    *,
    timestamp_tag: str,
) -> Path:
    """Export a combined historical ranked CSV across all titles ever stored in SQLite."""
    combined_dir = base_outputs_dir / "historical"
    combined_dir.mkdir(parents=True, exist_ok=True)
    buckets = build_report_rows(all_titles, all_comick_map)
    out_path = combined_dir / f"combined_historical_ranked_{timestamp_tag}.csv"
    return _write_csv_utf8_sig(out_path, COMPLETE_COLUMNS, buckets["complete_ranked_results"])
