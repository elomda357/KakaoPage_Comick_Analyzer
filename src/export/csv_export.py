"""Popularity ranking and Excel-compatible UTF-8-SIG CSV & XLSX report exporters."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Optional

import pandas as pd

from src.core.logger import get_logger
from src.database.models import ComickResult, KakaoTitle

logger = get_logger("export.csv")

COMPLETE_COLUMNS = [
    "Rank",
    "Korean Title",
    "Alternative Titles",
    "KakaoPage ID",
    "Category",
    "Views Raw",
    "Views Numeric",
    "KakaoPage URL",
    "Comick Status",
    "Coverage Detail",
    "Comick Title",
    "Comick URL",
    "Match Confidence",
    "Latest Chapter",
    "Scanlation Groups",
    "Verification Date",
]

KAKAO_DISCOVERED_COLUMNS = [
    "Rank",
    "Korean Title",
    "Alternative Titles",
    "KakaoPage ID",
    "Category",
    "Category IDs",
    "Authors",
    "Views Raw",
    "Views Numeric",
    "Episode Count",
    "Completed",
    "KakaoPage URL",
    "Discovery Timestamp",
]

UNCERTAIN_COLUMNS = [
    "Rank",
    "Korean Title",
    "Possible Comick Title",
    "Similarity Score",
    "KakaoPage URL",
    "Comick URL",
    "Reason for Uncertainty",
    "Category",
    "Views Raw",
    "Views Numeric",
    "KakaoPage ID",
    "Match Stage",
    "Verification Date",
]


def sort_titles_by_popularity(titles: list[KakaoTitle]) -> list[KakaoTitle]:
    """Deduplicate by kakao_id and sort by view_count DESC with missing views at the bottom."""
    dedup: dict[str, KakaoTitle] = {}
    for t in titles:
        if t.kakao_id not in dedup:
            dedup[t.kakao_id] = t
        else:
            existing = dedup[t.kakao_id]
            for cid in t.category_ids:
                if cid not in existing.category_ids:
                    existing.category_ids.append(cid)
            for clab in t.category_labels:
                if clab not in existing.category_labels:
                    existing.category_labels.append(clab)
            if existing.view_count is None and t.view_count is not None:
                existing.view_count = t.view_count
                existing.view_count_raw = t.view_count_raw

    return sorted(
        dedup.values(),
        key=lambda t: (
            t.view_count is None,  # False (has views) before True (missing views)
            -(t.view_count or 0),  # Descending view count
            t.kakao_id,            # Deterministic tie-breaker
        ),
    )


def _format_category_display(title: KakaoTitle) -> str:
    if title.category_labels:
        return " | ".join(title.category_labels)
    if title.category_name_en and title.category_name_en not in title.category_name:
        return f"{title.category_name} ({title.category_name_en})"
    return title.category_name or title.category_id


def _merge_alt_titles(title: KakaoTitle, comick: Optional[ComickResult]) -> str:
    alts: list[str] = []
    for a in title.alternative_titles:
        if a and a != title.korean_title and a not in alts:
            alts.append(a)
    if comick and comick.comick_alt_titles:
        for a in comick.comick_alt_titles:
            if a and a != title.korean_title and a not in alts:
                alts.append(a)
    return " | ".join(alts[:15])


def _write_csv_utf8_sig(path: Path, columns: list[str], rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return path


def build_report_rows(
    titles: list[KakaoTitle],
    comick_map: dict[str, ComickResult],
) -> dict[str, list[dict[str, Any]]]:
    """Build ranked row lists for all 5 CSV reports from sorted unique titles and Comick results."""
    ranked_titles = sort_titles_by_popularity(titles)

    kakao_rows: list[dict[str, Any]] = []
    complete_rows: list[dict[str, Any]] = []
    found_rows: list[dict[str, Any]] = []
    not_found_rows: list[dict[str, Any]] = []
    uncertain_rows: list[dict[str, Any]] = []

    for idx, title in enumerate(ranked_titles, start=1):
        res = comick_map.get(title.kakao_id)
        cat_display = _format_category_display(title)
        views_raw = title.view_count_raw if title.view_count_raw is not None else ""
        views_num: Any = title.view_count if title.view_count is not None else ""

        kakao_rows.append(
            {
                "Rank": idx,
                "Korean Title": title.korean_title,
                "Alternative Titles": " | ".join(title.alternative_titles),
                "KakaoPage ID": title.kakao_id,
                "Category": cat_display,
                "Category IDs": " | ".join(title.category_ids or [title.category_id]),
                "Authors": title.authors,
                "Views Raw": views_raw,
                "Views Numeric": views_num,
                "Episode Count": title.episode_count if title.episode_count is not None else "",
                "Completed": "" if title.is_completed is None else ("Yes" if title.is_completed else "No"),
                "KakaoPage URL": title.kakao_url,
                "Discovery Timestamp": title.discovery_timestamp,
            }
        )

        if res is None:
            comick_status = "Not Checked"
            coverage_detail = "Not Checked"
            comick_title = ""
            comick_url = ""
            match_conf: Any = ""
            latest_ch = ""
            groups = ""
            ver_date = ""
        else:
            comick_status = res.comick_status_bucket
            coverage_detail = res.match_status
            comick_title = res.comick_title or ""
            comick_url = res.comick_url or ""
            match_conf = round(res.match_score, 2) if res.match_score is not None else ""
            latest_ch = res.latest_chapter or ""
            groups = ", ".join(res.scanlation_groups) if res.scanlation_groups else ""
            ver_date = res.verification_timestamp or ""

        complete_row = {
            "Rank": idx,
            "Korean Title": title.korean_title,
            "Alternative Titles": _merge_alt_titles(title, res),
            "KakaoPage ID": title.kakao_id,
            "Category": cat_display,
            "Views Raw": views_raw,
            "Views Numeric": views_num,
            "KakaoPage URL": title.kakao_url,
            "Comick Status": comick_status,
            "Coverage Detail": coverage_detail,
            "Comick Title": comick_title,
            "Comick URL": comick_url,
            "Match Confidence": match_conf,
            "Latest Chapter": latest_ch,
            "Scanlation Groups": groups,
            "Verification Date": ver_date,
        }
        complete_rows.append(complete_row)

        if res is not None:
            if res.comick_status_bucket == "Found":
                found_row = dict(complete_row)
                found_row["Rank"] = len(found_rows) + 1
                found_rows.append(found_row)
            elif res.comick_status_bucket == "Not Found":
                nf_row = dict(complete_row)
                nf_row["Rank"] = len(not_found_rows) + 1
                not_found_rows.append(nf_row)
            elif res.comick_status_bucket == "Uncertain":
                uncertain_rows.append(
                    {
                        "Rank": len(uncertain_rows) + 1,
                        "Korean Title": title.korean_title,
                        "Possible Comick Title": res.comick_title or "",
                        "Similarity Score": round(res.match_score, 2),
                        "KakaoPage URL": title.kakao_url,
                        "Comick URL": res.comick_url or "",
                        "Reason for Uncertainty": res.uncertainty_reason or "Below auto-accept confidence threshold",
                        "Category": cat_display,
                        "Views Raw": views_raw,
                        "Views Numeric": views_num,
                        "KakaoPage ID": title.kakao_id,
                        "Match Stage": res.match_stage,
                        "Verification Date": ver_date,
                    }
                )

    return {
        "kakao_discovered": kakao_rows,
        "complete_ranked_results": complete_rows,
        "comick_found": found_rows,
        "not_found_on_comick": not_found_rows,
        "uncertain_matches": uncertain_rows,
    }


def export_csv_reports(
    output_dir: Path,
    titles: list[KakaoTitle],
    comick_map: dict[str, ComickResult],
    *,
    export_excel: bool = True,
) -> dict[str, Path]:
    """Write all required CSV reports (UTF-8-SIG) and optional multi-sheet Excel workbook."""
    output_dir.mkdir(parents=True, exist_ok=True)
    buckets = build_report_rows(titles, comick_map)

    paths: dict[str, Path] = {
        "kakao_discovered": _write_csv_utf8_sig(
            output_dir / "kakao_discovered.csv", KAKAO_DISCOVERED_COLUMNS, buckets["kakao_discovered"]
        ),
        "complete_ranked_results": _write_csv_utf8_sig(
            output_dir / "complete_ranked_results.csv", COMPLETE_COLUMNS, buckets["complete_ranked_results"]
        ),
        "comick_found": _write_csv_utf8_sig(
            output_dir / "comick_found.csv", COMPLETE_COLUMNS, buckets["comick_found"]
        ),
        "not_found_on_comick": _write_csv_utf8_sig(
            output_dir / "not_found_on_comick.csv", COMPLETE_COLUMNS, buckets["not_found_on_comick"]
        ),
        "uncertain_matches": _write_csv_utf8_sig(
            output_dir / "uncertain_matches.csv", UNCERTAIN_COLUMNS, buckets["uncertain_matches"]
        ),
    }

    if export_excel:
        xlsx_path = output_dir / "complete_ranked_results.xlsx"
        try:
            with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
                pd.DataFrame(buckets["not_found_on_comick"], columns=COMPLETE_COLUMNS).to_excel(
                    writer, sheet_name="Not Found on Comick", index=False
                )
                pd.DataFrame(buckets["complete_ranked_results"], columns=COMPLETE_COLUMNS).to_excel(
                    writer, sheet_name="Complete Ranked", index=False
                )
                pd.DataFrame(buckets["comick_found"], columns=COMPLETE_COLUMNS).to_excel(
                    writer, sheet_name="Found on Comick", index=False
                )
                pd.DataFrame(buckets["uncertain_matches"], columns=UNCERTAIN_COLUMNS).to_excel(
                    writer, sheet_name="Uncertain Matches", index=False
                )
                pd.DataFrame(buckets["kakao_discovered"], columns=KAKAO_DISCOVERED_COLUMNS).to_excel(
                    writer, sheet_name="Kakao Discovered", index=False
                )
            paths["excel_workbook"] = xlsx_path
        except Exception as exc:
            logger.warning(f"Excel (.xlsx) export skipped due to error: {exc}")

    return paths


def validate_exported_csvs(paths: dict[str, Path]) -> dict[str, Any]:
    """Validate that generated CSV files exist, have valid UTF-8-SIG encoding, and parse cleanly."""
    report: dict[str, Any] = {"valid": True, "files": {}}
    for name, path in paths.items():
        if not path.exists():
            report["valid"] = False
            report["files"][name] = {"exists": False, "error": "Missing file"}
            continue
        if path.suffix.lower() == ".csv":
            try:
                raw_bytes = path.read_bytes()
                has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
                with path.open("r", encoding="utf-8-sig", newline="") as fh:
                    reader = csv.DictReader(fh)
                    row_count = sum(1 for _ in reader)
                report["files"][name] = {
                    "exists": True,
                    "size_bytes": len(raw_bytes),
                    "utf8_sig_bom": has_bom,
                    "row_count": row_count,
                }
                if not has_bom:
                    report["valid"] = False
            except Exception as exc:
                report["valid"] = False
                report["files"][name] = {"exists": True, "error": str(exc)}
        else:
            report["files"][name] = {"exists": True, "size_bytes": path.stat().st_size}
    return report
