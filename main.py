"""Local & Remote Multi-Platform CLI entry point for Korean Comics Discovery & Comick Coverage Analyzer."""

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
from src.multi_pipeline import MultiPlatformPipeline, MultiPlatformResult
from src.platforms import get_default_registry
from src.ui.cli_selector import (
    interactive_select_multi_platform_categories,
    print_multi_platform_categories_table,
    print_platform_availability_table,
)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="KakaoPage_Comick_Analyzer",
        description=(
            "Multi-platform Korean webtoon & comic discovery engine "
            "(KakaoPage, Naver Webtoon, Naver Series, Kakao Webtoon, MrBlue, RIDI) "
            "with cross-platform deduplication and Comick.dev translation coverage analysis."
        ),
    )
    parser.add_argument("--config", default="config.yaml", help="Path to YAML configuration file (default: config.yaml)")
    parser.add_argument("--base-dir", default=None, help="Override base directory for database, outputs, and logs")
    parser.add_argument(
        "--platforms",
        default=None,
        help=(
            "Comma-separated platform IDs to enable (e.g. 'kakao_page,naver_webtoon,mrblue' or 'all'). "
            "Available: kakao_page, naver_webtoon, naver_series, kakao_webtoon, mrblue, ridi"
        ),
    )
    parser.add_argument("--list-platforms", action="store_true", help="Probe live accessibility & capabilities of all platforms, then exit")
    parser.add_argument("--list-categories", action="store_true", help="Discover and display live categories for enabled platforms, then exit")
    parser.add_argument(
        "--categories",
        default=None,
        help=(
            "Comma-separated category IDs (e.g. 'kakao_page::10:122,naver_webtoon::genre:ACTION,mrblue::webtoon:action' "
            "or unprefixed like '10:122' when a single platform is selected)"
        ),
    )
    parser.add_argument(
        "--exclude",
        default=None,
        help="Comma-separated category IDs to exclude (e.g. 'kakao_page::10:119,mrblue::webtoon:erotic')",
    )
    parser.add_argument("--all", dest="select_all", action="store_true", help="Select all categories across all enabled platforms")
    parser.add_argument("--fresh", action="store_true", help="Start a completely fresh execution instead of resuming")
    parser.add_argument("--no-resume", action="store_true", help="Disable resuming incomplete checkpoints")
    parser.add_argument("--refresh-comick", action="store_true", help="Recheck all works on Comick ignoring cache")
    parser.add_argument("--compare-new-only", action="store_true", help="Compare only works not previously verified on Comick")
    parser.add_argument("--skip-crawl", action="store_true", help="Skip crawling and compare/export existing DB titles")
    parser.add_argument("--skip-comick", action="store_true", help="Skip Comick comparison and only crawl & export platform titles")
    parser.add_argument("--max-pages", type=int, default=None, help="Optional cap on pages per category (default: crawl ALL pages)")
    parser.add_argument("--no-naver-details", action="store_true", help="Skip Naver Webtoon favoriteCount detail fetches (rank-only ultra-fast mode)")
    parser.add_argument("--naver-series-details", action="store_true", help="Fetch Naver Series detail pages for exact download counts")
    parser.add_argument("--comick-concurrency", type=int, default=None, help="Override Comick search concurrency")
    parser.add_argument("--auto-accept-threshold", type=float, default=None, help="Override Found confidence threshold (default: 95.0)")
    parser.add_argument("--possible-threshold", type=float, default=None, help="Override Uncertain confidence threshold (default: 70.0)")
    parser.add_argument("--no-excel", action="store_true", help="Skip .xlsx workbook generation (still exports UTF-8-SIG CSVs)")
    parser.add_argument("--non-interactive", action="store_true", help="Disable live terminal UI (ideal for VPS/cron/CI logs)")
    parser.add_argument("--log-level", default=None, help="Logging verbosity (DEBUG, INFO, WARNING, ERROR)")
    return parser


def _split_csv_arg(val: Optional[str]) -> list[str]:
    if not val:
        return []
    return [x.strip() for x in val.split(",") if x.strip()]


def _parse_platform_scoped_ids(
    tokens: list[str],
    enabled_platforms: list[str],
) -> tuple[dict[str, list[str]], set[str]]:
    """Map tokens like 'naver_webtoon::genre:ACTION' or '10:122' into per-platform dicts."""
    by_plat: dict[str, list[str]] = {p: [] for p in enabled_platforms}
    all_for: set[str] = set()
    default_plat = enabled_platforms[0] if len(enabled_platforms) == 1 else "kakao_page"

    for tok in tokens:
        if "::" in tok:
            plat, cid = tok.split("::", 1)
            if plat in by_plat:
                if cid.upper() == "ALL":
                    all_for.add(plat)
                else:
                    by_plat[plat].append(cid)
        elif tok.upper() == "ALL":
            for p in enabled_platforms:
                all_for.add(p)
        else:
            if default_plat in by_plat:
                by_plat[default_plat].append(tok)
    return by_plat, all_for


def print_multi_platform_summary(result: MultiPlatformResult, console: Console) -> None:
    totals = result.summary["totals"]
    by_plat = result.summary["by_platform"]
    integrity = result.summary["integrity_report"]

    plat_table = Table(title=f"Multi-Platform Execution Complete — {result.execution.execution_id}")
    plat_table.add_column("Platform", style="bold magenta")
    plat_table.add_column("Status", justify="center")
    plat_table.add_column("Popularity Metric", style="cyan")
    plat_table.add_column("Titles", justify="right", style="white")
    plat_table.add_column("Found", justify="right", style="green")
    plat_table.add_column("Not Found", justify="right", style="bold yellow")
    plat_table.add_column("Uncertain", justify="right", style="dim")

    for pid, stats in by_plat.items():
        plat_table.add_row(
            pid,
            str(stats["status"]).upper(),
            str(stats["popularity_metric_type"]),
            f"{stats['titles_count']:,}",
            f"{stats['found_on_comick']:,}",
            f"{stats['not_found_on_comick']:,}",
            f"{stats['uncertain_matches']:,}",
        )
    console.print(plat_table)

    console.print(
        Panel(
            f"Total Platform Listings: [bold]{totals['total_platform_listings']:,}[/bold] | "
            f"Unified Unique Works: [bold]{totals['unique_unified_works']:,}[/bold]\n"
            f"Cross-Platform Duplicates: [bold green]{totals['cross_platform_confirmed_duplicates']:,}[/bold green] confirmed, "
            f"[bold yellow]{totals['cross_platform_uncertain_duplicates']:,}[/bold yellow] uncertain\n"
            f"Comick Totals: Found={totals['found_on_comick']:,} | "
            f"Not Found={totals['not_found_on_comick']:,} | "
            f"Uncertain={totals['uncertain_matches']:,} | "
            f"Errors={totals['comick_errors']:,}\n"
            f"Reports saved to: [bold green]{result.output_dir}[/bold green]",
            title="Summary",
            border_style="green",
        )
    )

    if integrity["warnings"]:
        console.print(
            Panel(
                "\n".join(f"- {w}" for w in integrity["warnings"][:10]),
                title="[bold yellow]Platform & Integrity Warnings[/bold yellow]",
                border_style="yellow",
            )
        )


async def async_main(argv: Optional[list[str]] = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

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
        for pcfg in config.platforms.values():
            pcfg.max_pages_per_category = args.max_pages
    if args.no_naver_details:
        config.get_platform_config("naver_webtoon").fetch_details = False
    if args.naver_series_details:
        config.get_platform_config("naver_series").fetch_details = True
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
    if args.no_excel:
        config.execution.export_excel = False
    if args.log_level:
        config.execution.log_level = args.log_level

    registry = get_default_registry()
    if args.platforms:
        req_plats = _split_csv_arg(args.platforms)
        if any(p.lower() == "all" for p in req_plats):
            enabled_platforms = registry.list_platform_ids()
        else:
            enabled_platforms = [p for p in req_plats if p in registry.list_platform_ids()]
            unknown = [p for p in req_plats if p not in registry.list_platform_ids()]
            if unknown:
                print(f"Unknown platform(s): {', '.join(unknown)}. Valid: {', '.join(registry.list_platform_ids())}")
                return 2
        for pid in registry.list_platform_ids():
            config.get_platform_config(pid).enabled = pid in enabled_platforms
    else:
        enabled_platforms = [pid for pid in registry.list_platform_ids() if config.get_platform_config(pid).enabled]

    config.ensure_directories()
    setup_logging(
        level=config.execution.log_level,
        log_dir=config.paths.resolve_logs_dir(),
        console=args.non_interactive,
    )

    console = Console()
    async with MultiPlatformPipeline(config, registry=registry) as pipeline:
        console.print(
            f"[bold cyan]Probing & discovering live categories across {len(enabled_platforms)} platform(s): "
            f"{', '.join(enabled_platforms)}...[/bold cyan]"
        )
        cats_by_plat, avail_by_plat = await pipeline.discover_all_categories(enabled_platforms)

        if args.list_platforms:
            print_platform_availability_table(avail_by_plat, console=console)
            return 0

        if args.list_categories:
            print_platform_availability_table(avail_by_plat, console=console)
            print_multi_platform_categories_table(cats_by_plat, console=console)
            return 0

        inc_tokens = _split_csv_arg(args.categories)
        exc_tokens = _split_csv_arg(args.exclude)
        select_all_global = bool(args.select_all)

        if not inc_tokens and not select_all_global and not args.skip_crawl:
            if args.non_interactive:
                console.print(
                    "[bold red]In --non-interactive mode, specify --categories <platform::id,...> or --all.[/bold red]"
                )
                return 2
            enabled_platforms, inc_map, exc_map, select_all_global = interactive_select_multi_platform_categories(
                cats_by_plat, avail_by_plat, console=console
            )
            all_for_plats = {p for p, v in inc_map.items() if "ALL" in v}
        else:
            inc_map, all_for_plats = _parse_platform_scoped_ids(inc_tokens, enabled_platforms)
            exc_map, _ = _parse_platform_scoped_ids(exc_tokens, enabled_platforms)

        result = await pipeline.run(
            enabled_platforms=enabled_platforms,
            all_categories_by_platform=cats_by_plat,
            initial_availability=avail_by_plat,
            include_by_platform=inc_map,
            exclude_by_platform=exc_map,
            select_all_platforms=select_all_global,
            select_all_for_platforms=all_for_plats,
            fresh=args.fresh,
            skip_crawl=args.skip_crawl,
            skip_comick=args.skip_comick,
            use_rich_live=not args.non_interactive,
        )
        print_multi_platform_summary(result, console)
    return 0


def main() -> None:
    try:
        code = asyncio.run(async_main())
        sys.exit(code)
    except KeyboardInterrupt:
        print("\nExecution interrupted by user. SQLite checkpoints preserved for resumption.")
        sys.exit(130)


if __name__ == "__main__":
    main()
