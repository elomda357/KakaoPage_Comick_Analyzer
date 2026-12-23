"""Generates and validates the Multi-Platform Google Colab notebook (notebooks/KakaoPage_Comick_Analyzer.ipynb).

Supports zero-upload Google Colab execution directly from GitHub (`git clone` / `git pull`)
while storing SQLite checkpoints, logs, and timestamped multi-platform reports in Google Drive.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Optional

import nbformat
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook


def build_notebook(
    *,
    github_owner: Optional[str] = "elomda357",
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
            f"""{colab_badge}# Multi-Platform Korean Comics Discovery & Comick Translation Coverage Analyzer

Standalone Google Colab runner backed directly by the shared GitHub Python repository (`src/`).
Supports **6 independent Korean platforms** out of the box (and extensible to future connectors):
**KakaoPage** · **Naver Webtoon** · **Naver Series** · **Kakao Webtoon (Migrated Hub)** · **MrBlue** · **RIDI**

**Zero manual file uploads:** Cell 1 automatically syncs the latest code from GitHub into Colab, while saving your persistent SQLite checkpoints, logs, and timestamped multi-platform reports permanently in Google Drive.

### Workflow Overview
1. **Cell 1 — Initialization & Permissions**: Authenticate Google Drive once, auto-sync latest code from GitHub (`git clone` / `git pull`), install dependencies, and verify disk/DB readiness.
2. **Cell 2 — Multi-Platform Availability & Category Selection**: Probe live accessibility for all 6 platforms, dynamically discover categories per platform, enable/disable platforms, and select/exclude genres interactively.
3. **Cell 3 — Per-Platform Concurrency & Matching Configuration**: Configure independent concurrency per platform, Naver detail enrichment, resume/refresh options, and Comick matching thresholds.
4. **Cell 4 — Parallel Multi-Platform Crawling**: Run all enabled platform crawlers in parallel with fault isolation, independent rate limits, and SQLite checkpoints.
5. **Cell 5 — Cross-Platform Deduplication & Comick.dev Comparison**: Identify shared works across platforms (creating unified `work_id`s without losing source records) and query Comick.dev once per unique work with SQLite caching.
6. **Cell 6 — Platform-Aware Ranking & Google Drive Export**: Export per-platform CSVs (for enabled platforms only), `all_platform_titles.csv`, `not_found_on_comick.csv`, `comick_found.csv`, `uncertain_matches.csv`, `cross_platform_duplicates.csv`, `.xlsx`, and `platform_availability_report.json` to Google Drive."""
        ),
        new_markdown_cell(
            """## Cell 1 — Initialization, GitHub Auto-Sync & Google Drive Permissions

Run this cell **once** per Colab session to mount Google Drive, pull the latest codebase from GitHub automatically, install packages, and verify SQLite access."""
        ),
        new_code_cell(
            f'''# === CELL 1: INITIALIZATION, GITHUB AUTO-SYNC & PERMISSIONS ===
import importlib
import os
import sys
import subprocess
from pathlib import Path

GITHUB_REPO_URL = "{repo_url}"
GITHUB_BRANCH = "{github_branch}"

IN_COLAB = "google.colab" in sys.modules
DRIVE_ROOT = Path("/content/drive/MyDrive/KakaoPage_Comick_Analyzer")

if IN_COLAB:
    from google.colab import auth, drive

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


CODE_DIR = None
if IN_COLAB and GITHUB_REPO_URL:
    local_clone_dir = Path("/content/KakaoPage_Comick_Analyzer")
    clone_url = _resolve_clone_url(GITHUB_REPO_URL)
    if (local_clone_dir / ".git").exists():
        print(f"Pulling latest code from GitHub ({{GITHUB_BRANCH}})...")
        subprocess.check_call(["git", "-C", str(local_clone_dir), "fetch", "--depth", "1", "origin", GITHUB_BRANCH])
        subprocess.check_call(["git", "-C", str(local_clone_dir), "checkout", "-B", GITHUB_BRANCH, f"origin/{{GITHUB_BRANCH}}"])
        subprocess.check_call(["git", "-C", str(local_clone_dir), "reset", "--hard", f"origin/{{GITHUB_BRANCH}}"])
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
    CODE_DIR = next((p for p in CANDIDATE_CODE_DIRS if (p / "src" / "multi_pipeline.py").exists()), None)

if CODE_DIR is None:
    raise FileNotFoundError("Could not locate KakaoPage_Comick_Analyzer source directory ('src/multi_pipeline.py').")

if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

# Purge any stale `src.*` modules from sys.modules so re-running Cell 1 after a GitHub update
# always imports the newly pulled codebase cleanly without requiring a manual Colab runtime restart!
_purged = 0
for _mod_name in [m for m in list(sys.modules) if m == "src" or m.startswith("src.")]:
    del sys.modules[_mod_name]
    _purged += 1
importlib.invalidate_caches()
if _purged:
    print(f"Reloaded {{_purged}} cached src.* modules after syncing latest code.")

_git_rev = "local"
if (CODE_DIR / ".git").exists():
    _git_rev = subprocess.check_output(
        ["git", "-C", str(CODE_DIR), "rev-parse", "--short", "HEAD"], text=True
    ).strip()

print("Verifying required Python packages...")
subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "-r", str(CODE_DIR / "requirements.txt")])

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
            "outputs_dir": ".",
            "logs_dir": "logs",
        }}
    }},
)
config.ensure_directories()
logger = setup_logging(level=config.execution.log_level, log_dir=config.paths.resolve_logs_dir(), console=True)

async with AnalyzerDatabase(config.paths.resolve_database_path()) as _db_check:
    _prev_runs = await _db_check.list_executions(limit=5)

print("\\n=== Initialization Complete ===")
print(f"Python version : {{env_report['python_version']}}")
print(f"Code source    : {{CODE_DIR}} (git: {{_git_rev}})")
print(f"Storage folder : {{env_report['project_dir']}}")
print(f"Free disk space: {{env_report['disk_free_gb']}} GB / {{env_report['disk_total_gb']}} GB")
print(f"SQLite DB path : {{config.paths.resolve_database_path()}} (previous runs: {{len(_prev_runs)}})")
print("Proceed to Cell 2 to probe platforms and choose categories.")'''
        ),
        new_markdown_cell(
            """## Cell 2 — Multi-Platform Availability & Interactive Category Selection

Probes all 6 registered Korean platforms in parallel (with fault isolation), reports honest live accessibility & native popularity metrics, and lets you enable/disable platforms and pick or exclude categories organized by platform."""
        ),
        new_code_cell(
            """# === CELL 2: MULTI-PLATFORM AVAILABILITY & CATEGORY SELECTION ===
import pandas as pd
from IPython.display import display

from src.multi_pipeline import MultiPlatformPipeline
from src.platforms import get_default_registry
from src.ui.colab_ui import MultiPlatformSelectorWidget

registry = get_default_registry()
all_platform_ids = registry.list_platform_ids()
print(f"Probing live categories across {len(all_platform_ids)} platforms: {', '.join(all_platform_ids)}...")

async with MultiPlatformPipeline(config, registry=registry) as _mp:
    categories_by_platform, availability_by_platform = await _mp.discover_all_categories(all_platform_ids)

avail_df = pd.DataFrame(
    [
        {
            "Platform": pid,
            "Status": rep.status.upper(),
            "Accessible": rep.accessible,
            "Categories": rep.categories_discovered,
            "Popularity Metric": rep.popularity_metric_type,
            "Note": "; ".join((rep.errors or rep.technical_limitations)[:1])[:120],
        }
        for pid, rep in availability_by_platform.items()
    ]
)
display(avail_df)

platform_selector = MultiPlatformSelectorWidget(categories_by_platform, availability_by_platform)
platform_selector.show()"""
        ),
        new_markdown_cell(
            """## Cell 3 — Per-Platform Discovery & Matching Configuration

Tune independent worker concurrency per platform, toggle Naver Webtoon `favoriteCount` enrichment, resume/refresh options, and Comick matching thresholds (sensible defaults pre-loaded)."""
        ),
        new_code_cell(
            """# === CELL 3: DISCOVERY & MATCHING CONFIGURATION ===
from src.ui.colab_ui import DiscoveryConfigWidget

enabled_platforms, include_by_platform, exclude_by_platform = platform_selector.get_resolved_selection()
if not enabled_platforms:
    raise ValueError("No platforms enabled in Cell 2! Enable at least one platform above.")

print(f"Enabled platforms ({len(enabled_platforms)}): {', '.join(enabled_platforms)}")
for _p in enabled_platforms:
    print(f"  - {_p}: {len(include_by_platform.get(_p, []))} selected, {len(exclude_by_platform.get(_p, []))} excluded")

config_widget = DiscoveryConfigWidget(config)
config_widget.show()"""
        ),
        new_markdown_cell(
            """## Cell 4 — Parallel Multi-Platform Crawling

Crawls every selected category across all enabled platforms in parallel with independent rate limits, error isolation (one failing platform never stops the others), and continuous SQLite checkpoints."""
        ),
        new_code_cell(
            """# === CELL 4: PARALLEL MULTI-PLATFORM CRAWLING ===
import asyncio
from src.core.checkpoint import CheckpointManager
from src.core.logger import attach_execution_log, detach_handler
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.database.models import PlatformAvailabilityReport
from src.platforms import get_default_registry
from src.platforms.base import PlatformCrawlOutcome, resolve_platform_category_selection
from src.ui.colab_ui import ColabProgressTracker

config = config_widget.apply_to_config()
enabled_platforms, include_by_platform, exclude_by_platform = platform_selector.get_resolved_selection()
registry = get_default_registry()

selected_categories_by_platform = {}
excluded_categories_by_platform = {}
for _p in enabled_platforms:
    res, exc = resolve_platform_category_selection(
        categories_by_platform.get(_p, []),
        include_ids=include_by_platform.get(_p, []),
        exclude_ids=exclude_by_platform.get(_p, []),
    )
    selected_categories_by_platform[_p] = res
    excluded_categories_by_platform[_p] = exc

flat_sel = [c.qualified_id for plist in selected_categories_by_platform.values() for c in plist]
flat_exc = [f"{p}::{cid}" for p, cids in excluded_categories_by_platform.items() for cid in cids]

colab_progress_crawl = ColabProgressTracker()
progress_crawl = ProgressDisplay(enabled=True, use_rich_live=False, callback=colab_progress_crawl.update)
progress_crawl.metrics.set_phase(f"Crawling {len(enabled_platforms)} Platforms in Parallel")
progress_crawl.metrics.total_categories_selected = len(flat_sel)

category_integrity_reports = []
crawl_availability = dict(availability_by_platform)

async with AnalyzerDatabase(config.paths.resolve_database_path()) as db:
    ckpt = CheckpointManager(db, config)
    current_execution, current_output_dir, current_resumed = await ckpt.start_or_resume_execution(
        selected_categories=flat_sel or [f"{p}::NONE" for p in enabled_platforms],
        excluded_categories=flat_exc,
        resume=config.execution.resume,
        fresh=not config.execution.resume,
    )
    log_h = attach_execution_log(current_output_dir / "logs.txt", level=config.execution.log_level)
    try:
        async def _run_one(pid: str):
            sel = selected_categories_by_platform.get(pid, [])
            if not sel:
                return PlatformCrawlOutcome(platform=pid, availability=crawl_availability[pid])
            try:
                conn = registry.create(pid, config, db, progress=progress_crawl)
                return await conn.crawl_categories(
                    sel,
                    all_categories=categories_by_platform.get(pid, []),
                    excluded_category_ids=excluded_categories_by_platform.get(pid, []),
                    execution_id=current_execution.execution_id,
                    resume=config.execution.resume,
                    refresh_existing=True,
                )
            except Exception as exc:
                rep = PlatformAvailabilityReport(
                    platform=pid, display_name=pid, enabled=True, accessible=False, status="failed", errors=[str(exc)]
                )
                return PlatformCrawlOutcome(platform=pid, availability=rep)

        outcomes = await asyncio.gather(*(_run_one(p) for p in enabled_platforms))
        for out in outcomes:
            crawl_availability[out.platform] = out.availability
            category_integrity_reports.extend(out.category_integrity)
            progress_crawl.metrics.categories_completed += len(selected_categories_by_platform.get(out.platform, []))
        progress_crawl.refresh(force=True)
        discovered_platform_titles = await db.get_platform_titles_for_execution(current_execution.execution_id)
    finally:
        detach_handler(log_h)

crawl_metrics_snapshot = progress_crawl.metrics.to_dict()
print(f"\\nMulti-platform crawl complete for execution {current_execution.execution_id}!")
print(f"Total source listings saved in SQLite: {len(discovered_platform_titles):,}")
for _p in enabled_platforms:
    _av = crawl_availability[_p]
    print(f"  - {_p:15s}: status={_av.status:<11s} titles={_av.titles_discovered:,} metric={_av.popularity_metric_type}")"""
        ),
        new_markdown_cell(
            """## Cell 5 — Cross-Platform Duplicate Detection & Comick.dev Comparison

Detects duplicate works across platforms (creating unified `work_id`s while preserving every source listing and isolating uncertain cross-platform pairs), then queries Comick.dev **once per unique work** using SQLite normalized-title caching."""
        ),
        new_code_cell(
            """# === CELL 5: CROSS-PLATFORM DEDUPLICATION & COMICK.DEV COMPARISON ===
from src.comick.search import ComickComparator
from src.core.logger import attach_execution_log, detach_handler
from src.core.progress import ProgressDisplay
from src.database.database import AnalyzerDatabase
from src.matching.deduplicator import CrossPlatformDeduplicator
from src.ui.colab_ui import ColabProgressTracker

colab_progress_comick = ColabProgressTracker()
progress_comick = ProgressDisplay(enabled=True, use_rich_live=False, callback=colab_progress_comick.update)

async with AnalyzerDatabase(config.paths.resolve_database_path()) as db:
    discovered_platform_titles = await db.get_platform_titles_for_execution(current_execution.execution_id)
    log_h = attach_execution_log(current_output_dir / "logs.txt", level=config.execution.log_level)
    try:
        deduper = CrossPlatformDeduplicator(config.deduplication)
        dedup_outcome = deduper.deduplicate(discovered_platform_titles)
        discovered_platform_titles = dedup_outcome.titles
        cross_platform_matches = dedup_outcome.all_matches
        if discovered_platform_titles:
            await db.upsert_platform_titles(
                discovered_platform_titles, execution_id=current_execution.execution_id, refresh_existing=True
            )
        if cross_platform_matches:
            await db.save_cross_platform_matches(current_execution.execution_id, cross_platform_matches)

        comparator = ComickComparator(config, db, progress=progress_comick)
        comick_results_map = await comparator.compare_platform_titles(
            discovered_platform_titles,
            refresh=config.execution.refresh_comick,
            compare_new_only=config.execution.compare_new_only,
        )
        comick_detail_restricted = comparator.detail_enrichment_restricted
    finally:
        detach_handler(log_h)

comick_metrics_snapshot = progress_comick.metrics.to_dict()
print(f"\\nDeduplication & Comick comparison complete!")
print(f"Total listings: {len(discovered_platform_titles):,} -> Unified works: {dedup_outcome.unified_work_count:,}")
print(f"Cross-platform matches: {len(dedup_outcome.confirmed_matches):,} confirmed, {len(dedup_outcome.uncertain_matches):,} uncertain")"""
        ),
        new_markdown_cell(
            """## Cell 6 — Platform-Aware Popularity Ranking & Google Drive Export

Exports separate platform-specific CSVs (for enabled sources only), combined `all_platform_titles.csv`, `not_found_on_comick.csv`, `comick_found.csv`, `uncertain_matches.csv`, `cross_platform_duplicates.csv`, `.xlsx`, and `platform_availability_report.json` to your timestamped Google Drive execution folder."""
        ),
        new_code_cell(
            """# === CELL 6: PLATFORM-AWARE RANKING & GOOGLE DRIVE EXPORT ===
import pandas as pd
from IPython.display import display

from src.core.checkpoint import CheckpointManager
from src.database.database import AnalyzerDatabase
from src.export.multi_export import generate_multi_platform_reports
from src.platforms import get_default_registry

extra_notes = []
if globals().get("comick_detail_restricted"):
    extra_notes.append(
        "Comick optional detail/chapter endpoints (/comic/{slug}, /chapters) returned HTTP 403 "
        "(Cloudflare protection); matching used /v1.0/search directly and scanlation groups were left blank."
    )

async with AnalyzerDatabase(config.paths.resolve_database_path()) as db:
    discovered_platform_titles = await db.get_platform_titles_for_execution(current_execution.execution_id)
    summary = generate_multi_platform_reports(
        current_output_dir,
        execution=current_execution,
        config=config,
        enabled_platforms=enabled_platforms,
        selected_categories_by_platform=selected_categories_by_platform,
        excluded_categories_by_platform=excluded_categories_by_platform,
        titles=discovered_platform_titles,
        comick_map=comick_results_map,
        availability_reports=crawl_availability,
        category_integrity=category_integrity_reports,
        cross_platform_matches=cross_platform_matches,
        registry=get_default_registry(),
        resumed=current_resumed,
        metrics_snapshot={"crawl": crawl_metrics_snapshot, "comick": comick_metrics_snapshot},
        extra_integrity_notes=extra_notes,
    )
    final_status = "completed_with_warnings" if summary["integrity_report"]["warnings"] else "completed"
    await CheckpointManager(db, config).finalize_execution(
        current_execution.execution_id,
        total_titles=len(discovered_platform_titles),
        status=final_status,
        notes="; ".join(summary["integrity_report"]["warnings"][:5]) or None,
    )

totals = summary["totals"]
print("=" * 70)
print(f"MULTI-PLATFORM EXECUTION COMPLETE: {current_execution.execution_id}")
print("=" * 70)
print(f"Total source listings    : {totals['total_platform_listings']:,}")
print(f"Unified unique works     : {totals['unique_unified_works']:,}")
print(f"Cross-platform dupes     : {totals['cross_platform_confirmed_duplicates']:,} confirmed / {totals['cross_platform_uncertain_duplicates']:,} uncertain")
print(f"Found on Comick          : {totals['found_on_comick']:,}")
print(f"Not found on Comick      : {totals['not_found_on_comick']:,}")
print(f"Uncertain Comick matches : {totals['uncertain_matches']:,}")
print(f"CSV Validation passed    : {summary['validation']['valid']}")
print(f"\\nSaved to Google Drive    : {current_output_dir}")

print("\\n--- Per-Platform Summary ---")
display(pd.DataFrame.from_dict(summary["by_platform"], orient="index"))

print("\\n--- Top 15 Titles NOT Found on Comick ---")
nf_df = pd.read_csv(current_output_dir / "not_found_on_comick.csv", encoding="utf-8-sig")
display(nf_df.head(15))

print("\\n--- Cross-Platform Duplicate Matches (Sample) ---")
dup_df = pd.read_csv(current_output_dir / "cross_platform_duplicates.csv", encoding="utf-8-sig")
display(dup_df.head(15))"""
        ),
    ]

    return new_notebook(
        cells=cells,
        metadata={
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python", "version": "3.11.0"},
            "colab": {"name": "KakaoPage_Comick_Analyzer.ipynb", "provenance": []},
        },
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Multi-Platform KakaoPage_Comick_Analyzer.ipynb")
    parser.add_argument("--github-owner", default="elomda357", help="GitHub username or org owning the repo")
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
    print(f"Generated and validated multi-platform Colab notebook: {out_path}")


if __name__ == "__main__":
    main()
