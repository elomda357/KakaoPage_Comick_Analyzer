"""Interactive terminal selectors for single-platform (legacy) and multi-platform discovery."""

from __future__ import annotations

from typing import Optional

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src.database.models import Category, PlatformAvailabilityReport, PlatformCategory
from src.kakao.categories import resolve_category_selection
from src.platforms.base import resolve_platform_category_selection


def print_platform_availability_table(
    availability_map: dict[str, PlatformAvailabilityReport],
    *,
    console: Optional[Console] = None,
) -> None:
    """Display honest live accessibility, metric type, and limitations for all registered platforms."""
    con = console or Console()
    table = Table(title="MULTI-PLATFORM AVAILABILITY & CAPABILITY MATRIX")
    table.add_column("Platform ID", style="bold cyan")
    table.add_column("Name", style="bold white")
    table.add_column("Status", justify="center")
    table.add_column("Categories", justify="right", style="yellow")
    table.add_column("Popularity Metric", style="green")
    table.add_column("Notes / Limitations", style="dim")

    for pid, rep in availability_map.items():
        if rep.status == "ok":
            st = "[bold green]OK[/bold green]"
        elif rep.status == "degraded":
            st = "[bold yellow]DEGRADED[/bold yellow]"
        elif rep.status == "skipped":
            st = "[dim]SKIPPED[/dim]"
        else:
            st = f"[bold red]{rep.status.upper()}[/bold red]"

        note = "; ".join(rep.errors[:1] or rep.technical_limitations[:1])[:95]
        table.add_row(
            pid,
            rep.display_name,
            st,
            str(rep.categories_discovered),
            rep.popularity_metric_type,
            note,
        )
    con.print(table)


def print_multi_platform_categories_table(
    categories_by_platform: dict[str, list[PlatformCategory]],
    *,
    selected_qualified: Optional[set[str]] = None,
    excluded_qualified: Optional[set[str]] = None,
    console: Optional[Console] = None,
) -> list[PlatformCategory]:
    """Render dynamically discovered categories organized by platform. Returns flat 1-based list."""
    con = console or Console()
    sel = selected_qualified or set()
    exc = excluded_qualified or set()
    flat: list[PlatformCategory] = []

    table = Table(title="MULTI-PLATFORM CATEGORY SELECTOR (Live Discovered)")
    table.add_column("#", style="bold cyan", justify="right", width=4)
    table.add_column("State", justify="center", width=7)
    table.add_column("Platform", style="bold magenta", width=15)
    table.add_column("Category ID", style="dim", width=22)
    table.add_column("Korean Name", style="bold white")
    table.add_column("English Name", style="green")
    table.add_column("Est.", justify="right", style="yellow")

    for pid, cats in categories_by_platform.items():
        for cat in cats:
            flat.append(cat)
            qid = cat.qualified_id
            if qid in exc:
                state = "[bold red][EXC][/bold red]"
            elif qid in sel:
                state = "[bold green][X][/bold green]"
            else:
                state = "[ ]"
            prefix = "* " if cat.is_root else "  "
            est = f"{cat.total_count_estimate:,}" if cat.total_count_estimate is not None else "--"
            table.add_row(
                str(len(flat)),
                state,
                pid,
                cat.category_id,
                f"{prefix}{cat.category_name}",
                cat.category_name_en,
                est,
            )
    con.print(table)
    return flat


def interactive_select_multi_platform_categories(
    categories_by_platform: dict[str, list[PlatformCategory]],
    availability_map: dict[str, PlatformAvailabilityReport],
    *,
    console: Optional[Console] = None,
) -> tuple[list[str], dict[str, list[str]], dict[str, list[str]], bool]:
    """Interactive terminal selector allowing multi-platform + per-platform category include/exclude."""
    con = console or Console()
    print_platform_availability_table(availability_map, console=con)

    include_by_plat: dict[str, set[str]] = {p: set() for p in categories_by_platform}
    exclude_by_plat: dict[str, set[str]] = {p: set() for p in categories_by_platform}
    select_all_global = False
    select_all_plat: set[str] = set()

    help_text = (
        "Commands:\n"
        "  [bold]1 3 12[/bold]                   Toggle categories by # or platform::id\n"
        "  [bold]all[/bold]                      Select ALL categories across ALL accessible platforms\n"
        "  [bold]all <platform_id>[/bold]        Select ALL categories inside one platform (e.g. 'all naver_webtoon')\n"
        "  [bold]ex <nums/ids>[/bold]            Exclude specific categories (e.g. 'ex 4 8')\n"
        "  [bold]clear[/bold]                    Clear all selections & exclusions\n"
        "  [bold]start[/bold]                    Review final multi-platform selection and start\n"
        "  [bold]quit[/bold]                     Cancel and exit"
    )

    while True:
        resolved_by_plat: dict[str, list[PlatformCategory]] = {}
        eff_sel: set[str] = set()
        eff_exc: set[str] = set()
        for pid, pcats in categories_by_platform.items():
            res, norm_exc = resolve_platform_category_selection(
                pcats,
                include_ids=sorted(include_by_plat[pid]),
                exclude_ids=sorted(exclude_by_plat[pid]),
                select_all=(select_all_global or pid in select_all_plat),
            )
            resolved_by_plat[pid] = res
            for c in res:
                eff_sel.add(c.qualified_id)
            for cid in norm_exc:
                eff_exc.add(f"{pid}::{cid}")

        flat = print_multi_platform_categories_table(
            categories_by_platform,
            selected_qualified=eff_sel,
            excluded_qualified=eff_exc,
            console=con,
        )
        total_sel = sum(len(v) for v in resolved_by_plat.values())
        active_plats = [p for p, v in resolved_by_plat.items() if v]
        con.print(
            Panel(
                f"Selected: [bold green]{total_sel}[/bold green] categories across "
                f"[bold magenta]{len(active_plats)}[/bold magenta] platform(s) ({', '.join(active_plats) or 'none'}) | "
                f"Excluded: [bold red]{len(eff_exc)}[/bold red]\n\n{help_text}",
                border_style="cyan",
            )
        )

        cmd = input("Selection command > ").strip()
        if not cmd:
            continue
        low = cmd.lower()

        if low in ("q", "quit", "exit"):
            raise SystemExit("Cancelled by user.")

        if low == "all":
            select_all_global = True
            select_all_plat.clear()
            for s in include_by_plat.values():
                s.clear()
            continue

        if low.startswith("all "):
            target_p = cmd.split(" ", 1)[1].strip()
            if target_p in categories_by_platform:
                select_all_plat.add(target_p)
            else:
                con.print(f"[yellow]Unknown platform: {target_p}[/yellow]")
            continue

        if low == "clear":
            select_all_global = False
            select_all_plat.clear()
            for s in include_by_plat.values():
                s.clear()
            for s in exclude_by_plat.values():
                s.clear()
            continue

        def _parse_multi_tokens(raw: str) -> list[PlatformCategory]:
            toks = [t.strip() for t in raw.replace(",", " ").split() if t.strip()]
            by_qid = {c.qualified_id: c for c in flat}
            picked: list[PlatformCategory] = []
            for tok in toks:
                if tok in by_qid:
                    picked.append(by_qid[tok])
                elif tok.isdigit() and 1 <= int(tok) <= len(flat):
                    picked.append(flat[int(tok) - 1])
            return picked

        if low.startswith("ex ") or low.startswith("exclude "):
            arg = cmd.split(" ", 1)[1]
            for cat in _parse_multi_tokens(arg):
                s = exclude_by_plat[cat.platform]
                if cat.category_id in s:
                    s.remove(cat.category_id)
                else:
                    s.add(cat.category_id)
            continue

        if low in ("start", "go", "run", "confirm"):
            if total_sel == 0:
                con.print("[bold red]Select at least one category first![/bold red]")
                continue
            con.print("\n[bold cyan]Final Multi-Platform Selection:[/bold cyan]")
            for pid, cats in resolved_by_plat.items():
                if cats:
                    con.print(f"  [bold magenta]{pid}[/bold magenta] ({len(cats)} categories):")
                    for c in cats[:15]:
                        con.print(f"    - [{c.category_id}] {c.display_label}")
                    if len(cats) > 15:
                        con.print(f"    ... (+{len(cats) - 15} more)")
            confirm = input("Confirm and start discovery? [Y/n] > ").strip().lower()
            if confirm in ("", "y", "yes"):
                out_inc: dict[str, list[str]] = {}
                for pid in categories_by_platform:
                    if select_all_global or pid in select_all_plat:
                        out_inc[pid] = ["ALL"]
                    else:
                        out_inc[pid] = sorted(include_by_plat[pid])
                out_exc = {pid: sorted(exclude_by_plat[pid]) for pid in categories_by_platform}
                return active_plats, out_inc, out_exc, select_all_global
            continue

        toggled = _parse_multi_tokens(cmd)
        if not toggled:
            con.print(f"[yellow]Unrecognized command: {cmd!r}[/yellow]")
            continue
        select_all_global = False
        for cat in toggled:
            s = include_by_plat[cat.platform]
            if cat.category_id in s:
                s.remove(cat.category_id)
            else:
                s.add(cat.category_id)
                exclude_by_plat[cat.platform].discard(cat.category_id)


# ---------------------------------------------------------------------------
# Legacy Single-Platform KakaoPage Selector (retained for compatibility)
# ---------------------------------------------------------------------------


def print_categories_table(
    categories: list[Category],
    *,
    selected_ids: Optional[set[str]] = None,
    excluded_ids: Optional[set[str]] = None,
    console: Optional[Console] = None,
) -> None:
    con = console or Console()
    sel = selected_ids or set()
    exc = excluded_ids or set()

    table = Table(title="KAKAOPAGE CATEGORY SELECTOR (Live Discovered)", show_lines=False)
    table.add_column("#", style="bold cyan", justify="right", width=4)
    table.add_column("State", justify="center", width=7)
    table.add_column("Category ID", style="dim", width=11)
    table.add_column("Korean Name", style="bold white")
    table.add_column("English Name", style="green")
    table.add_column("Est. Titles", justify="right", style="yellow")

    for idx, cat in enumerate(categories, start=1):
        if cat.category_id in exc:
            state = "[bold red][EXC][/bold red]"
        elif cat.category_id in sel:
            state = "[bold green][X][/bold green]"
        else:
            state = "[ ]"
        prefix = "[bold magenta]*[/bold magenta] " if cat.is_root else "  "
        est = f"{cat.total_count_estimate:,}" if cat.total_count_estimate is not None else "--"
        table.add_row(str(idx), state, cat.category_id, f"{prefix}{cat.category_name}", cat.category_name_en, est)
    con.print(table)


def interactive_select_categories(
    categories: list[Category],
    *,
    console: Optional[Console] = None,
) -> tuple[list[str], list[str], bool]:
    """Legacy single-platform KakaoPage interactive selector."""
    con = console or Console()
    selected: set[str] = set()
    excluded: set[str] = set()
    select_all = False

    while True:
        resolved, norm_exc = resolve_category_selection(
            categories,
            include_ids=sorted(selected),
            exclude_ids=sorted(excluded),
            select_all=select_all,
        )
        print_categories_table(
            categories,
            selected_ids={c.category_id for c in resolved},
            excluded_ids=set(norm_exc),
            console=con,
        )
        cmd = input("Selection command (nums/all/webtoons/ex <n>/clear/start/quit) > ").strip()
        if not cmd:
            continue
        low = cmd.lower()
        if low in ("q", "quit", "exit"):
            raise SystemExit("Cancelled by user.")
        if low == "all":
            select_all = True
            selected.clear()
        elif low in ("webtoon", "webtoons"):
            select_all = False
            selected.update(c.category_id for c in categories if c.category_uid == 10 and not c.is_root)
        elif low == "clear":
            select_all = False
            selected.clear()
            excluded.clear()
        elif low in ("start", "go", "run", "confirm") and resolved:
            return sorted(selected), sorted(excluded), select_all
        else:
            is_ex = low.startswith("ex ") or low.startswith("exclude ")
            raw = cmd.split(" ", 1)[1] if is_ex else cmd
            valid_ids = {c.category_id for c in categories}
            for tok in raw.replace(",", " ").split():
                cid = tok if tok in valid_ids else (categories[int(tok) - 1].category_id if tok.isdigit() and 1 <= int(tok) <= len(categories) else None)
                if not cid:
                    continue
                target = excluded if is_ex else selected
                if cid in target:
                    target.remove(cid)
                else:
                    target.add(cid)
