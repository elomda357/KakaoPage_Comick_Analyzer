"""Generates and validates notebooks/KakaoPage_Comick_Analyzer.ipynb using nbformat.

Supports zero-upload Google Colab execution directly from GitHub (`git clone` / `git pull`)
while storing SQLite checkpoints, logs, and timestamped execution reports in Google Drive.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Optional

import nbformat
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook


def build_notebook(
    *,
    github_owner: Optional[str] = None,
    github_repo: str = "KakaoPage_Comick_Analyzer",
    github_branch: str = "main",
) -> nbformat.NotebookNode:
    repo_url = (
        f"https://github.com/{github_owner}/{github_repo}.git"
        if github_owner
        else ""
    )
    colab_badge = ""
    if github_owner:
        colab_url = (
            f"https://colab.research.google.com/github/{github_owner}/{github_repo}"
            f"/blob/{github_branch}/notebooks/KakaoPage_Comick_Analyzer.ipynb"
        )
        colab_badge = (
            f"[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)]({colab_url})\n\n"
        )

    cells = [
        new_markdown_cell(
            f"""{colab_badge}# KakaoPage Discovery & Comick Translation Coverage Analyzer

Standalone Google Colab runner backed directly by the shared GitHub Python repository (`src/`).
**No manual file uploads needed:** Cell 1 automatically syncs the latest code directly from GitHub into Colab, while saving your persistent SQLite database, logs, and timestamped CSV/Excel reports permanently in Google Drive.

### Workflow Overview
1. **Cell 1 — Initialization & Permissions**: Authenticate Google Drive once, auto-sync latest code from GitHub (`git clone` / `git pull`), install dependencies, and verify disk/DB readiness.
2. **Cell 2 — Category Selection**: Dynamically discover live KakaoPage categories and select/exclude genres interactively (no manual Korean ID typing!).
3. **Cell 3 — Discovery Configuration**: Tune concurrency, retries, resume/refresh modes, and Comick matching thresholds (sensible defaults pre-filled).
4. **Cell 4 — KakaoPage Crawling**: Crawl every page of all selected categories with automatic checkpoint recovery and view-count normalization.
5. **Cell 5 — Comick.dev Comparison**: Compare all discovered titles asynchronously against Comick.dev with 5-stage matching and SQLite result caching.
6. **Cell 6 — Ranking & Export**: Rank by KakaoPage view count descending, validate and export Excel-compatible UTF-8-SIG CSV + XLSX reports to a timestamped Google Drive folder."""
        ),
        new_markdown_cell(
            """## Cell 1 — Initialization, GitHub Auto-Sync & Google Drive Permissions

Run this cell **once** at the start of your Colab session to:
- Authenticate your Google account and mount Google Drive at `/content/drive` (minimal access for saving your SQLite state, logs, and reports).
- Automatically clone or pull (`git pull`) the latest codebase from GitHub into `/content/KakaoPage_Comick_Analyzer` — zero manual file uploads!
- Install/verify required Python packages.
- Create `MyDrive/KakaoPage_Comick_Analyzer/{database,logs,executions}` and verify disk space, Python version, networking libraries, logging, config, and SQLite access."""
        ),
        new_code_cell(
            f'''# === CELL 1: INITIALIZATION, GITHUB AUTO-SYNC & PERMISSIONS ===
import os
import sys
import subprocess
from pathlib import Path

# GitHub repository configuration (auto-cloned / auto-updated in Colab so you never upload files manually)
GITHUB_REPO_URL = "{repo_url}"  # Set automatically when linked to GitHub
GITHUB_BRANCH = "{github_branch}"

# 1. Detect Colab environment, authenticate once, and mount Google Drive
IN_COLAB = "google.colab" in sys.modules
DRIVE_ROOT = Path("/content/drive/MyDrive/KakaoPage_Comick_Analyzer")

if IN_COLAB:
    from google.colab import auth, drive

    # Authenticate only if Drive is not already mounted (avoids re-prompting on reruns)
    if not Path("/content/drive/MyDrive").exists():
        print("Authenticating Google Colab user for Google Drive storage access...")
        auth.authenticate_user()
        drive.mount("/content/drive")
    else:
        print("Google Drive is already mounted at /content/drive.")
    PROJECT_DATA_DIR = DRIVE_ROOT
else:
    print("Running outside Google Colab (local Jupyter mode).")
    PROJECT_DATA_DIR = Path.cwd().resolve()


def _resolve_clone_url(repo_url: str) -> str:
    """If the repo is private and a Colab Secret named GITHUB_TOKEN exists, inject it safely without printing."""
    if not repo_url or not IN_COLAB:
        return repo_url
    try:
        from google.colab import userdata

        token = userdata.get("GITHUB_TOKEN")
        if token and repo_url.startswith("https://github.com/"):
            return repo_url.replace("https://github.com/", f"https://{{token}}@github.com/", 1)
    except Exception:
        pass
    return repo_url


# 2. Sync latest codebase from GitHub automatically in Colab (or use local folder if running locally)
CODE_DIR = None
if IN_COLAB and GITHUB_REPO_URL:
    local_clone_dir = Path("/content/KakaoPage_Comick_Analyzer")
    clone_url = _resolve_clone_url(GITHUB_REPO_URL)
    if (local_clone_dir / ".git").exists():
        print(f"Updating existing GitHub checkout in {{local_clone_dir}} (branch: {{GITHUB_BRANCH}})...")
        subprocess.check_call(["git", "-C", str(local_clone_dir), "fetch", "origin", GITHUB_BRANCH])
        subprocess.check_call(["git", "-C", str(local_clone_dir), "checkout", GITHUB_BRANCH])
        subprocess.check_call(["git", "-C", str(local_clone_dir), "pull", "--ff-only", "origin", GITHUB_BRANCH])
    else:
        print(f"Cloning repository from {{GITHUB_REPO_URL}} (branch: {{GITHUB_BRANCH}})...")
        subprocess.check_call(
            ["git", "clone", "--depth", "1", "--branch", GITHUB_BRANCH, clone_url, str(local_clone_dir)]
        )
    CODE_DIR = local_clone_dir

if CODE_DIR is None:
    CANDIDATE_CODE_DIRS = [
        Path("/content/KakaoPage_Comick_Analyzer"),
        PROJECT_DATA_DIR,
        Path.cwd().resolve(),
        Path.cwd().resolve().parent,
    ]
    CODE_DIR = next((p for p in CANDIDATE_CODE_DIRS if (p / "src" / "pipeline.py").exists()), None)

if CODE_DIR is None:
    raise FileNotFoundError(
        "Could not locate the KakaoPage_Comick_Analyzer source directory ('src/pipeline.py').\\n"
        "Set GITHUB_REPO_URL above (e.g. 'https://github.com/<user>/KakaoPage_Comick_Analyzer.git') "
        "or place the project in /content/drive/MyDrive/KakaoPage_Comick_Analyzer."
    )

if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))
print(f"Using codebase at: {{CODE_DIR}}")

# 3. Install / verify required dependencies cleanly
req_file = CODE_DIR / "requirements.txt"
print("Verifying required Python packages...")
subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "-r", str(req_file)])

# 4. Verify environment, directories, disk space, logging, config, and SQLite access
from src.core.config import load_config
from src.core.logger import setup_logging
from src.database.database import AnalyzerDatabase
from src.ui.colab_ui import check_environment_readiness

env_report = check_environment_readiness(PROJECT_DATA_DIR)
assert env_report["drive_accessible"], "Google Drive storage is not writable!"
assert env_report["all_libraries_ready"], f"Missing libraries: {{env_report['libraries']}}"

config = load_config(
    CODE_DIR / "config.yaml",
    overrides={{
        "paths": {{
            "base_dir": str(PROJECT_DATA_DIR),
            "database_file": "database/analyzer_state.db",
            "outputs_dir": ".",  # Saves executions directly into MyDrive/KakaoPage_Comick_Analyzer/executions/
            "logs_dir": "logs",
        }}
    }},
)
config.ensure_directories()
logger = setup_logging(
    level=config.execution.log_level,
    log_dir=config.paths.resolve_logs_dir(),
    console=True,
)

# Verify SQLite connection & schema initialization
async with AnalyzerDatabase(config.paths.resolve_database_path()) as _db_check:
    _prev_runs = await _db_check.list_executions(limit=5)

print("\\n=== Initialization Complete ===")
print(f"Python version : {{env_report['python_version']}}")
print(f"Code source    : {{CODE_DIR}}")
print(f"Storage folder : {{env_report['project_dir']}}")
print(f"Free disk space: {{env_report['disk_free_gb']}} GB / {{env_report['disk_total_gb']}} GB")
print(f"SQLite DB path : {{config.paths.resolve_database_path()}} (previous runs recorded: {{len(_prev_runs)}})")
print("All dependencies and permissions verified. Proceed to Cell 2.")'''
        ),
        new_markdown_cell(
            """## Cell 2 — Dynamic KakaoPage Category Selection

Automatically fetches all live categories and genres from KakaoPage (preserving Korean names, English translations, and exact category IDs). Select multiple categories, select all, and optionally exclude unwanted genres before proceeding."""
        ),
        new_code_cell(
            """# === CELL 2: DYNAMIC KAKAOPAGE CATEGORY SELECTION ===
from src.database.database import AnalyzerDatabase
from src.kakao.crawler import KakaoPageCrawler
from src.ui.colab_ui import CategorySelectorWidget

print("Fetching live categories and genres from KakaoPage...")
async with AnalyzerDatabase(config.paths.resolve_database_path()) as db:
    crawler = KakaoPageCrawler(config, db)
    all_categories = await crawler.discover_and_store_categories()

print(f"Discovered {len(all_categories)} categories dynamically from KakaoPage.")
category_selector = CategorySelectorWidget(all_categories)
category_selector.show()"""
        ),
        new_markdown_cell(
            """## Cell 3 — Discovery & Matching Configuration

Adjust concurrency, retries, resume/refresh options, and Comick matching thresholds — or keep the sensible defaults and proceed straight to Cell 4."""
        ),
        new_code_cell(
            """# === CELL 3: DISCOVERY CONFIGURATION ===
from src.ui.colab_ui import DiscoveryConfigWidget

selected_categories, excluded_category_ids = category_selector.get_resolved_selection()
if not selected_categories:
    raise ValueError("No categories selected in Cell 2! Please select at least one category above.")

print(f"Confirmed {len(selected_categories)} categories (Excluded: {len(excluded_category_ids)}):")
for _c in selected_categories:
    print(f"  - [{_c.category_id}] {_c.display_label}")

config_widget = DiscoveryConfigWidget(config)
config_widget.show()"""
        ),
        new_markdown_cell(
            """## Cell 4 — KakaoPage Crawling

Crawls every available page across all selected categories with controlled concurrency, transient empty-page recovery, uncapped Webtoon fallback, view-count normalization, and continuous SQLite checkpoints."""
        ),
        new_code_cell(
            """# === CELL 4: KAKAOPAGE CRAWLING ===
from src.core.checkpoint import CheckpointManager
from src.core.logger import attach_execution_log, detach_handler
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.kakao.crawler import KakaoPageCrawler
from src.ui.colab_ui import ColabProgressTracker

config = config_widget.apply_to_config()
selected_categories, excluded_category_ids = category_selector.get_resolved_selection()
selected_ids = [c.category_id for c in selected_categories]

colab_progress_kakao = ColabProgressTracker()
progress_kakao = ProgressDisplay(
    enabled=True,
    use_rich_live=False,
    callback=colab_progress_kakao.update,
)

async with AnalyzerDatabase(config.paths.resolve_database_path()) as db:
    checkpoint_mgr = CheckpointManager(db, config)
    current_execution, current_output_dir, current_resumed = await checkpoint_mgr.start_or_resume_execution(
        selected_categories=selected_ids,
        excluded_categories=excluded_category_ids,
        resume=config.execution.resume,
        fresh=not config.execution.resume,
    )
    exec_log_handler = attach_execution_log(current_output_dir / "logs.txt", level=config.execution.log_level)
    try:
        crawler = KakaoPageCrawler(config, db, progress=progress_kakao)
        category_integrity_reports = await crawler.crawl_selected_categories(
            selected_categories,
            all_categories=all_categories,
            excluded_category_ids=excluded_category_ids,
            execution_id=current_execution.execution_id,
            resume=config.execution.resume,
            refresh_existing=config.execution.refresh_kakao_titles or True,
        )
        discovered_titles = await db.get_titles_for_execution(current_execution.execution_id)
    finally:
        detach_handler(exec_log_handler)

kakao_metrics_snapshot = progress_kakao.metrics.to_dict()
print(f"\\nKakaoPage crawl complete for execution {current_execution.execution_id}!")
print(f"Unique titles stored in SQLite: {len(discovered_titles):,}")
print(f"Execution output directory: {current_output_dir}")"""
        ),
        new_markdown_cell(
            """## Cell 5 — Comick.dev Comparison

Compares every discovered KakaoPage title against Comick.dev using parallel rate-limited requests, 5-stage matching (exact/KakaoID link -> alternative titles -> normalized -> RapidFuzz -> manual verification queue), and persistent SQLite caching."""
        ),
        new_code_cell(
            """# === CELL 5: COMICK.DEV COMPARISON ===
from src.comick.search import ComickComparator
from src.core.logger import attach_execution_log, detach_handler
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.ui.colab_ui import ColabProgressTracker

colab_progress_comick = ColabProgressTracker()
progress_comick = ProgressDisplay(
    enabled=True,
    use_rich_live=False,
    callback=colab_progress_comick.update,
)

async with AnalyzerDatabase(config.paths.resolve_database_path()) as db:
    discovered_titles = await db.get_titles_for_execution(current_execution.execution_id)
    exec_log_handler = attach_execution_log(current_output_dir / "logs.txt", level=config.execution.log_level)
    try:
        comparator = ComickComparator(config, db, progress=progress_comick)
        comick_results_map = await comparator.compare_titles(
            discovered_titles,
            refresh=config.execution.refresh_comick,
            compare_new_only=config.execution.compare_new_only,
        )
        comick_detail_restricted = comparator.detail_enrichment_restricted
    finally:
        detach_handler(exec_log_handler)

comick_metrics_snapshot = progress_comick.metrics.to_dict()
print(f"\\nComick comparison complete! Evaluated {len(comick_results_map):,} titles.")"""
        ),
        new_markdown_cell(
            """## Cell 6 — Ranking, Validation & Google Drive Export

Ranks all titles by normalized KakaoPage view count descending (missing view counts placed at the bottom), exports Excel-compatible UTF-8-SIG CSV & `.xlsx` reports plus JSON metadata and integrity diagnostics to Google Drive, validates every file, and previews top results."""
        ),
        new_code_cell(
            """# === CELL 6: RANKING AND EXPORT ===
import pandas as pd
from IPython.display import display

from src.core.checkpoint import CheckpointManager
from src.database.database import AnalyzerDatabase
from src.export.reports import export_combined_historical_dataset, generate_full_execution_reports

extra_notes = []
if globals().get("comick_detail_restricted"):
    extra_notes.append(
        "Comick optional detail/chapter endpoints (/comic/{slug}, /chapters) returned HTTP 403 "
        "(Cloudflare protection); matching used /v1.0/search directly and scanlation groups were left blank."
    )

async with AnalyzerDatabase(config.paths.resolve_database_path()) as db:
    discovered_titles = await db.get_titles_for_execution(current_execution.execution_id)
    comick_results_map = await db.get_comick_results_map([t.kakao_id for t in discovered_titles])

    summary = generate_full_execution_reports(
        current_output_dir,
        execution=current_execution,
        config=config,
        selected_categories=selected_categories,
        excluded_category_ids=excluded_category_ids,
        titles=discovered_titles,
        comick_map=comick_results_map,
        category_integrity=category_integrity_reports,
        resumed=current_resumed,
        total_raw_discovered=kakao_metrics_snapshot.get("titles_discovered", len(discovered_titles)),
        duplicates_removed=kakao_metrics_snapshot.get("duplicate_titles_removed", 0),
        metrics_snapshot={"kakao": kakao_metrics_snapshot, "comick": comick_metrics_snapshot},
        extra_integrity_notes=extra_notes,
    )

    combined_hist_path = None
    if config.execution.export_combined_history:
        all_db_titles = await db.get_titles_for_execution(None)
        all_db_comick = await db.get_comick_results_map([t.kakao_id for t in all_db_titles])
        combined_hist_path = export_combined_historical_dataset(
            config.paths.resolve_outputs_dir(),
            all_db_titles,
            all_db_comick,
            timestamp_tag=current_execution.execution_id,
        )

    final_status = "completed_with_warnings" if summary["integrity_report"]["warnings"] else "completed"
    checkpoint_mgr = CheckpointManager(db, config)
    await checkpoint_mgr.finalize_execution(
        current_execution.execution_id,
        total_titles=len(discovered_titles),
        status=final_status,
        notes="; ".join(summary["integrity_report"]["warnings"][:5]) or None,
    )

totals = summary["totals"]
print("=" * 65)
print(f"EXECUTION COMPLETE: {current_execution.execution_id}")
print("=" * 65)
print(f"Total discovered (raw)   : {totals['total_discovered_raw']:,}")
print(f"Total unique titles      : {totals['total_unique_titles']:,}")
print(f"Found on Comick          : {totals['found_on_comick']:,} "
      f"(Chapters: {totals['found_chapters_available']:,}, "
      f"Incomplete: {totals['found_incomplete_coverage']:,}, "
      f"No Chapters: {totals['found_no_chapters']:,})")
print(f"Not found on Comick      : {totals['not_found_on_comick']:,}")
print(f"Uncertain matches        : {totals['uncertain_matches']:,}")
print(f"Missing view counts      : {totals['missing_view_counts']:,}")
print(f"CSV Validation passed    : {summary['validation']['valid']}")
print(f"\\nAll results saved to     : {current_output_dir}")
if combined_hist_path:
    print(f"Combined historical CSV  : {combined_hist_path}")

if summary["integrity_report"]["warnings"]:
    print("\\nIntegrity Warnings:")
    for w in summary["integrity_report"]["warnings"]:
        print(f"  - {w}")

print("\\n--- Top 15 Highest-Ranked Titles NOT Found on Comick ---")
nf_df = pd.read_csv(current_output_dir / "not_found_on_comick.csv", encoding="utf-8-sig")
display(nf_df.head(15))

print("\\n--- Top 15 Highest-Ranked Titles Overall ---")
all_df = pd.read_csv(current_output_dir / "complete_ranked_results.csv", encoding="utf-8-sig")
display(all_df.head(15))"""
        ),
    ]

    nb = new_notebook(
        cells=cells,
        metadata={
            "kernelspec": {
                "display_name": "Python 3",
                "language": "python",
                "name": "python3",
            },
            "language_info": {
                "name": "python",
                "version": "3.11.0",
            },
            "colab": {
                "name": "KakaoPage_Comick_Analyzer.ipynb",
                "provenance": [],
            },
        },
    )
    return nb


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate KakaoPage_Comick_Analyzer.ipynb")
    parser.add_argument("--github-owner", default=None, help="GitHub username or org owning the repo")
    parser.add_argument("--github-repo", default="KakaoPage_Comick_Analyzer", help="GitHub repository name")
    parser.add_argument("--github-branch", default="main", help="GitHub branch name")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    out_path = repo_root / "notebooks" / "KakaoPage_Comick_Analyzer.ipynb"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    nb = build_notebook(
        github_owner=args.github_owner,
        github_repo=args.github_repo,
        github_branch=args.github_branch,
    )
    nbformat.validate(nb)
    with out_path.open("w", encoding="utf-8") as fh:
        nbformat.write(nb, fh)
    print(f"Generated and validated Colab notebook: {out_path}")


if __name__ == "__main__":
    main()
