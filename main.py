"""Local & Remote CLI entry point for KakaoPage Discovery & Comick Coverage Analyzer."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Optional

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src.core.config import AppConfig, load_config
from src.core.logger import setup_logging
from src.pipeline import AnalyzerPipeline, PipelineResult
from src.ui.cli_selector import interactive_select_categories, print_categories_table


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="KakaoPage_Comick_Analyzer",
        description="Discover KakaoPage titles across categories, rank by view count, and analyze Comick.dev translation coverage.",
    )
    parser.add_argument("--config", default="config.yaml", help="Path to YAML configuration file (default: config.yaml)")
    parser.add_argument("--base-dir", default=None, help="Override base directory for database, outputs, and logs")
    parser.add_argument("--list-categories", action="store_true", help="Discover and display live KakaoPage categories, then exit")
    parser.add_argument(
        "--categories",
        default=None,
        help="Comma-separated category IDs to include (e.g. '10:122,10:112' or '10:0' for all Webtoons)",
    )
    parser.add_argument(
        "--exclude",
        default=None,
        help="Comma-separated category IDs to exclude (e.g. '10:119,10:121')",
    )
    parser.add_argument("--all", dest="select_all", action="store_true", help="Select all discovered categories")
    parser.add_argument("--fresh", action="store_true", help="Start a completely fresh execution instead of resuming")
    parser.add_argument("--no-resume", action="store_true", help="Disable resuming incomplete checkpoints")
    parser.add_argument("--refresh-comick", action="store_true", help="Recheck all titles on Comick ignoring cache")
    parser.add_argument("--compare-new-only", action="store_true", help="Compare only titles not previously verified on Comick")
    parser.add_argument("--skip-crawl", action="store_true", help="Skip KakaoPage crawl and compare/export existing DB titles")
    parser.add_argument("--skip-comick", action="store_true", help="Skip Comick comparison and only crawl & export KakaoPage titles")
    parser.add_argument("--max-pages", type=int, default=None, help="Optional cap on pages per category (default: crawl ALL pages)")
    parser.add_argument("--kakao-concurrency", type=int, default=None, help="Override KakaoPage pagination concurrency")
    parser.add_argument("--comick-concurrency", type=int, default=None, help="Override Comick search concurrency")
    parser.add_argument("--auto-accept-threshold", type=float, default=None, help="Override Found confidence threshold (default: 95.0)")
    parser.add_argument("--possible-threshold", type=float, default=None, help="Override Uncertain confidence threshold (default: 70.0)")
    parser.add_argument("--combined-history", action="store_true", help="Also export combined historical CSV across all executions")
    parser.add_argument("--no-excel", action="store_true", help="Skip .xlsx workbook generation (still exports UTF-8-SIG CSVs)")
    parser.add_argument("--non-interactive", action="store_true", help="Disable live terminal UI (ideal for VPS/cron/CI logs)")
    parser.add_argument("--log-level", default=None, help="Logging verbosity (DEBUG, INFO, WARNING, ERROR)")
    return parser


def _split_csv_arg(val: Optional[str]) -> list[str]:
    if not val:
        return []
    return [x.strip() for x in val.split(",") if x.strip()]


def print_execution_summary(result: PipelineResult, console: Console) -> None:
    totals = result.summary["totals"]
    integrity = result.summary["integrity_report"]

    summary_table = Table(title=f"Execution Complete — {result.execution.execution_id}", show_header=False)
    summary_table.add_column("Metric", style="bold cyan")
    summary_table.add_column("Value", style="bold white", justify="right")

    summary_table.add_row("Total Discovered (Raw)", f"{totals['total_discovered_raw']:,}")
    summary_table.add_row("Unique Titles", f"{totals['total_unique_titles']:,}")
    summary_table.add_row("Duplicates Removed", f"{totals['duplicates_removed']:,}")
    summary_table.add_row("Found on Comick (Total)", f"{totals['found_on_comick']:,}")
    summary_table.add_row("  - Chapters Available", f"{totals['found_chapters_available']:,}")
    summary_table.add_row("  - Incomplete Coverage", f"{totals['found_incomplete_coverage']:,}")
    summary_table.add_row("  - No Chapters Available", f"{totals['found_no_chapters']:,}")
    summary_table.add_row("Not Found on Comick", f"[bold green]{totals['not_found_on_comick']:,}[/bold green]")
    summary_table.add_row("Uncertain Matches (Review)", f"[bold yellow]{totals['uncertain_matches']:,}[/bold yellow]")
    summary_table.add_row("Comick Search Errors", f"{totals['comick_errors']:,}")
    summary_table.add_row("Missing View Counts", f"{totals['missing_view_counts']:,}")
    summary_table.add_row("Integrity Status", integrity["status"].upper())

    console.print(summary_table)

    top_nf = result.summary.get("top_not_found_on_comick") or []
    if top_nf:
        top_table = Table(title="Top Ranked Titles NOT Found on Comick.dev")
        top_table.add_column("#", justify="right", style="cyan")
        top_table.add_column("Korean Title", style="bold white")
        top_table.add_column("Views", justify="right", style="green")
        top_table.add_column("Category", style="magenta")
        top_table.add_column("KakaoPage URL", style="dim")
        for row in top_nf:
            views_str = f"{row['views_numeric']:,}" if row["views_numeric"] is not None else "Unavailable"
            top_table.add_row(
                str(row["rank"]),
                row["korean_title"],
                views_str,
                row["category"],
                row["kakao_url"],
            )
        console.print(top_table)

    if integrity["warnings"]:
        console.print(
            Panel(
                "\n".join(f"- {w}" for w in integrity["warnings"]),
                title="[bold yellow]Integrity Warnings[/bold yellow]",
                border_style="yellow",
            )
        )

    console.print(
        Panel(
            f"[bold green]Reports saved to:[/bold green] {result.output_dir}\n"
            f"Primary discovery CSV: {result.output_dir / 'not_found_on_comick.csv'}\n"
            f"Complete ranked CSV:   {result.output_dir / 'complete_ranked_results.csv'}\n"
            f"Manual review queue:   {result.output_dir / 'uncertain_matches.csv'}\n"
            f"Execution summary:     {result.output_dir / 'summary.json'}",
            border_style="green",
        )
    )


async def async_main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    # Resolve config path relative to script dir if default 'config.yaml' not in CWD
    cfg_path = Path(args.config)
    if not cfg_path.exists() and args.config == "config.yaml":
        fallback_cfg = Path(__file__).resolve().parent / "config.yaml"
        if fallback_cfg.exists():
            cfg_path = fallback_cfg

    config: AppConfig = load_config(cfg_path if cfg_path.exists() else None)
    if args.base_dir:
        config.paths.base_dir = args.base_dir
    if args.max_pages is not None:
        config.kakao.max_pages_per_category = args.max_pages
    if args.kakao_concurrency is not None:
        config.kakao.pagination_concurrency = args.kakao_concurrency
    if args.comick_concurrency is not None:
        config.comick.search_concurrency = args.comick_concurrency
    if args.auto_accept_threshold is not None:
        config.matching.auto_accept_threshold = args.auto_accept_threshold
    if args.possible_threshold is not None:
        config.matching.possible_match_threshold = args.possible_threshold
    if args.no_resume:
        config.execution.resume = False
    if args.refresh_comick:
        config.execution.refresh_comick = True
    if args.compare_new_only:
        config.execution.compare_new_only = True
    if args.combined_history:
        config.execution.export_combined_history = True
    if args.no_excel:
        config.execution.export_excel = False
    if args.log_level:
        config.execution.log_level = args.log_level

    config.ensure_directories()
    setup_logging(
        level=config.execution.log_level,
        log_dir=config.paths.resolve_logs_dir(),
        console=args.non_interactive,
    )

    console = Console()
    async with AnalyzerPipeline(config) as pipeline:
        console.print("[bold cyan]Connecting to KakaoPage to dynamically discover categories...[/bold cyan]")
        all_categories = await pipeline.discover_categories(use_cache_fallback=args.skip_crawl)

        if args.list_categories:
            print_categories_table(all_categories, console=console)
            return 0

        include_ids = _split_csv_arg(args.categories)
        exclude_ids = _split_csv_arg(args.exclude)
        select_all = bool(args.select_all)

        if not include_ids and not select_all and not args.skip_crawl:
            if args.non_interactive:
                console.print(
                    "[bold red]In --non-interactive mode, specify --categories <ids> or --all.[/bold red]"
                )
                return 2
            include_ids, exclude_ids, select_all = interactive_select_categories(all_categories, console=console)

        result = await pipeline.run(
            all_categories=all_categories,
            include_category_ids=include_ids,
            exclude_category_ids=exclude_ids,
            select_all=select_all,
            fresh=args.fresh,
            skip_crawl=args.skip_crawl,
            skip_comick=args.skip_comick,
            use_rich_live=not args.non_interactive,
        )
        print_execution_summary(result, console)
    return 0


def main() -> None:
    try:
        code = asyncio.run(async_main())
        sys.exit(code)
    except KeyboardInterrupt:
        print("\nExecution interrupted by user. SQLite checkpoint has been preserved for resumption.")
        sys.exit(130)


if __name__ == "__main__":
    main()
