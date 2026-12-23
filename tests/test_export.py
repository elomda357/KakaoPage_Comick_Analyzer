"""Unit tests for UTF-8-SIG CSV/XLSX exports, popularity ranking, timestamped folders, and Colab notebook validation."""

import ast
import csv
import json
from pathlib import Path

import nbformat
import pandas as pd

from src.core.checkpoint import CheckpointManager
from src.core.config import AppConfig
from src.database.database import AnalyzerDatabase
from src.database.models import Category, CategoryIntegrityReport, ComickResult, ExecutionRecord, KakaoTitle
from src.export.csv_export import COMPLETE_COLUMNS, UNCERTAIN_COLUMNS
from src.export.reports import export_combined_historical_dataset, generate_full_execution_reports


async def test_exports_ranking_unicode_and_separate_execution_dirs(tmp_path):
    cfg = AppConfig()
    cfg.paths.base_dir = str(tmp_path)
    cfg.ensure_directories()

    async with AnalyzerDatabase(cfg.paths.resolve_database_path()) as db:
        ckpt = CheckpointManager(db, cfg)
        rec1, dir1, _ = await ckpt.start_or_resume_execution(["10:122"], [], resume=False, fresh=True)
        rec2, dir2, _ = await ckpt.start_or_resume_execution(["10:122"], [], resume=False, fresh=True)
        assert dir1 != dir2  # Never overwrites previous execution directory!
        assert dir1.exists() and dir2.exists()

    titles = [
        KakaoTitle("1", "중간 인기작", "https://page.kakao.com/content/1", "10:122", "웹툰 - 액션", "Comic - Action", 10, 122, view_count_raw="50만", view_count=500_000),
        KakaoTitle("2", "조회수 미공개작", "https://page.kakao.com/content/2", "10:122", "웹툰 - 액션", "Comic - Action", 10, 122, view_count_raw=None, view_count=None),
        KakaoTitle("3", "최고 인기 미번역작", "https://page.kakao.com/content/3", "10:122", "웹툰 - 액션", "Comic - Action", 10, 122, view_count_raw="1200만", view_count=12_000_000),
        KakaoTitle("4", "애매한 매칭작", "https://page.kakao.com/content/4", "10:122", "웹툰 - 액션", "Comic - Action", 10, 122, view_count_raw="300만", view_count=3_000_000),
    ]
    comick_map = {
        "1": ComickResult("1", "Found - Chapters Available", "Found", "c1", "h1", "mid-hit", "Mid Hit", ["중간 인기작"], "https://comick.dev/comic/mid-hit", "kr", 100.0, "stage1_exact_title", "", "120", 120, 120, False, ["en"], ["Asura"], True, "2026-12-23T00:00:00Z"),
        "2": ComickResult("2", "Not found on Comick", "Not Found", match_score=20.0, match_stage="no_reliable_match", verification_timestamp="2026-12-23T00:00:00Z"),
        "3": ComickResult("3", "Not found on Comick", "Not Found", match_score=10.0, match_stage="no_reliable_match", verification_timestamp="2026-12-23T00:00:00Z"),
        "4": ComickResult("4", "Uncertain - Manual Verification", "Uncertain", "c4", "h4", "ambig", "Ambiguous Match", [], "https://comick.dev/comic/ambig", "kr", 82.5, "stage4_fuzzy", "Possible fuzzy match (82.5%)", "15", 15, 15, False, ["en"], ["GroupX"], False, "2026-12-23T00:00:00Z"),
    }

    selected_cats = [Category("10:122", 10, 122, 82, "웹툰 - 액션", "Comic - Action", "10:0", 4, False)]
    integrity = [CategoryIntegrityReport("10:122", "웹툰 - 액션", expected_total=4, pages_discovered=1, pages_processed=1, unique_titles_collected=4)]

    summary = generate_full_execution_reports(
        dir1,
        execution=rec1,
        config=cfg,
        selected_categories=selected_cats,
        excluded_category_ids=["10:119"],
        titles=titles,
        comick_map=comick_map,
        category_integrity=integrity,
    )

    assert summary["validation"]["valid"] is True
    assert summary["totals"]["total_unique_titles"] == 4
    assert summary["totals"]["found_on_comick"] == 1
    assert summary["totals"]["not_found_on_comick"] == 2
    assert summary["totals"]["uncertain_matches"] == 1
    assert summary["totals"]["missing_view_counts"] == 1

    # Verify UTF-8-SIG BOM and exact popularity ordering (3 -> 4 -> 1 -> 2 with missing views LAST!)
    complete_csv = dir1 / "complete_ranked_results.csv"
    assert complete_csv.read_bytes().startswith(b"\xef\xbb\xbf")
    with complete_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert list(rows[0].keys()) == COMPLETE_COLUMNS
    assert [r["KakaoPage ID"] for r in rows] == ["3", "4", "1", "2"]
    assert rows[0]["Korean Title"] == "최고 인기 미번역작"
    assert rows[3]["Views Numeric"] == ""  # Never fabricated!

    # Verify not_found_on_comick.csv preserves ranking and contains ONLY Not Found titles
    with (dir1 / "not_found_on_comick.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        nf_rows = list(csv.DictReader(fh))
    assert [r["KakaoPage ID"] for r in nf_rows] == ["3", "2"]
    assert nf_rows[0]["Coverage Detail"] == "Not found on Comick"

    # Verify uncertain_matches.csv columns & content
    with (dir1 / "uncertain_matches.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        unc_rows = list(csv.DictReader(fh))
    assert list(unc_rows[0].keys()) == UNCERTAIN_COLUMNS
    assert len(unc_rows) == 1
    assert unc_rows[0]["Possible Comick Title"] == "Ambiguous Match"
    assert "82.5" in unc_rows[0]["Reason for Uncertainty"]

    # Verify Excel workbook readability
    xlsx = dir1 / "complete_ranked_results.xlsx"
    assert xlsx.exists()
    df = pd.read_excel(xlsx, sheet_name="Not Found on Comick")
    assert len(df) == 2
    assert df.iloc[0]["Korean Title"] == "최고 인기 미번역작"

    # Verify JSON metadata files
    info = json.loads((dir1 / "execution_info.json").read_text(encoding="utf-8"))
    assert info["execution_id"] == rec1.execution_id
    sel_json = json.loads((dir1 / "selected_categories.json").read_text(encoding="utf-8"))
    assert sel_json["excluded_category_ids"] == ["10:119"]

    # Verify combined historical export
    hist_path = export_combined_historical_dataset(cfg.paths.resolve_outputs_dir(), titles, comick_map, timestamp_tag="test")
    assert hist_path.exists()


def test_colab_notebook_is_valid_and_syntactically_clean():
    nb_path = Path(__file__).resolve().parent.parent / "notebooks" / "KakaoPage_Comick_Analyzer.ipynb"
    assert nb_path.exists(), "Colab notebook missing!"
    nb = nbformat.read(nb_path, as_version=4)
    nbformat.validate(nb)
    code_cells = [c for c in nb.cells if c.cell_type == "code"]
    assert len(code_cells) == 6
    for idx, cell in enumerate(code_cells, start=1):
        # Wrap cell source inside an async def so top-level Colab `await` syntax validates via ast.parse!
        indented = "\n".join("    " + line for line in cell.source.splitlines())
        ast.parse(f"async def _colab_cell_{idx}():\n{indented}\n")
