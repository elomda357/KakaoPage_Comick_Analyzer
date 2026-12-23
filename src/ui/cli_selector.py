"""Interactive terminal category selector with include, exclude, select-all, and review."""

from __future__ import annotations

from typing import Optional

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from src.database.models import Category
from src.kakao.categories import resolve_category_selection


def print_categories_table(
    categories: list[Category],
    *,
    selected_ids: Optional[set[str]] = None,
    excluded_ids: Optional[set[str]] = None,
    console: Optional[Console] = None,
) -> None:
    """Render dynamically discovered KakaoPage categories in a clean Rich table."""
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
        table.add_row(
            str(idx),
            state,
            cat.category_id,
            f"{prefix}{cat.category_name}",
            cat.category_name_en,
            est,
        )

    con.print(table)


def _parse_tokens(raw: str, categories: list[Category]) -> list[str]:
    """Accept comma/space-separated row numbers (1-based) or raw category_ids like '10:115'."""
    tokens = [t.strip() for t in raw.replace(",", " ").split() if t.strip()]
    valid_ids = {c.category_id for c in categories}
    out: list[str] = []
    for tok in tokens:
        if tok in valid_ids:
            out.append(tok)
        elif tok.isdigit():
            idx = int(tok)
            if 1 <= idx <= len(categories):
                out.append(categories[idx - 1].category_id)
    return out


def interactive_select_categories(
    categories: list[Category],
    *,
    console: Optional[Console] = None,
) -> tuple[list[str], list[str], bool]:
    """Prompt user interactively to select & exclude KakaoPage categories.

    Returns `(include_ids, exclude_ids, select_all_flag)`.
    """
    con = console or Console()
    selected: set[str] = set()
    excluded: set[str] = set()
    select_all = False

    help_text = (
        "Commands:\n"
        "  [bold]1 3 5[/bold] or [bold]10:115,10:122[/bold]  Toggle categories by # or ID\n"
        "  [bold]all[/bold]                     Select ALL categories\n"
        "  [bold]webtoons[/bold]                Select all Webtoon (웹툰) genres\n"
        "  [bold]clear[/bold]                   Clear all selections and exclusions\n"
        "  [bold]ex <nums/ids>[/bold]           Toggle excluded categories (e.g. 'ex 8' or 'ex 10:119')\n"
        "  [bold]start[/bold]                   Review resolved selection and start discovery\n"
        "  [bold]quit[/bold]                    Cancel and exit"
    )

    while True:
        resolved, norm_exc = resolve_category_selection(
            categories,
            include_ids=sorted(selected),
            exclude_ids=sorted(excluded),
            select_all=select_all,
        )
        effective_sel = {c.category_id for c in resolved}
        print_categories_table(categories, selected_ids=effective_sel, excluded_ids=set(norm_exc), console=con)
        con.print(
            Panel(
                f"Resolved selection: [bold green]{len(resolved)}[/bold green] categories "
                f"(Excluded: [bold red]{len(norm_exc)}[/bold red])\n\n{help_text}",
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
            select_all = True
            selected.clear()
            continue

        if low in ("webtoon", "webtoons"):
            select_all = False
            for c in categories:
                if c.category_uid == 10 and not c.is_root:
                    selected.add(c.category_id)
            continue

        if low == "clear":
            select_all = False
            selected.clear()
            excluded.clear()
            continue

        if low.startswith("ex ") or low.startswith("exclude "):
            arg = cmd.split(" ", 1)[1]
            for cid in _parse_tokens(arg, categories):
                if cid in excluded:
                    excluded.remove(cid)
                else:
                    excluded.add(cid)
            continue

        if low in ("start", "go", "run", "confirm"):
            if not resolved:
                con.print("[bold red]No categories selected! Pick at least one category first.[/bold red]")
                continue
            con.print("\n[bold cyan]Final Resolved Categories:[/bold cyan]")
            for c in resolved:
                con.print(f"  - [{c.category_id}] {c.display_label}")
            if norm_exc:
                con.print(f"[bold red]Excluded IDs:[/bold red] {', '.join(norm_exc)}")
            confirm = input("Confirm and start discovery? [Y/n] > ").strip().lower()
            if confirm in ("", "y", "yes"):
                return sorted(selected), sorted(excluded), select_all
            continue

        # Default: toggle numbers / IDs in included set
        toggled = _parse_tokens(cmd, categories)
        if not toggled:
            con.print(f"[yellow]Unrecognized command or invalid category number: {cmd!r}[/yellow]")
            continue
        select_all = False
        for cid in toggled:
            if cid in selected:
                selected.remove(cid)
            else:
                selected.add(cid)
                excluded.discard(cid)
