"""aide memory — Workspace memory management.

Read, search, and write workspace memory/history files.
"""

import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
memory_app = typer.Typer(name="memory", help="Workspace memory management")
console = Console(file=sys.__stdout__)


def _resolve_ws(workspace: str) -> Path:
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_path
    return resolve_workspace_path(auto_detect_workspace(workspace))


def _memory_layout(workspace: Path):
    from aide.cli.cmd._workspace import resolve_workspace_data_root
    from intent_claw.workspace.layout import workspace_layout
    return workspace_layout(resolve_workspace_data_root(str(workspace)))


@memory_app.command("show")
def memory_show(
    workspace: str = typer.Option("", "--workspace", "-w", help="Workspace"),
) -> None:
    """Show workspace `memory.md` contents."""
    ws = _resolve_ws(workspace)
    mem_file = _memory_layout(ws).memory_path
    if mem_file.exists():
        content = mem_file.read_text(encoding="utf-8")
        console.print(Panel(content.strip()[:3000], title=str(mem_file), border_style="cyan"))
        return
    console.print("[dim]No memory.md found.[/dim]")


@memory_app.command("search")
def memory_search(
    query: str = typer.Argument(..., help="Search keywords"),
    workspace: str = typer.Option("", "--workspace", "-w", help="Workspace"),
    limit: int = typer.Option(10, "--limit", "-n", help="Max results"),
) -> None:
    """Search workspace memory by keywords."""
    ws = _resolve_ws(workspace)
    layout = _memory_layout(ws)

    results = []
    if layout.memory_path.exists():
        _search_file(layout.memory_path, query, results)
    if layout.history_path.exists():
        _search_file(layout.history_path, query, results)

    if not results:
        console.print(f"[dim]No matches for '{query}'[/dim]")
        return

    # Sort by score descending
    results.sort(key=lambda x: x[1], reverse=True)
    table = Table(title=f"Memory search: '{query}'", show_header=True)
    table.add_column("File", style="dim")
    table.add_column("Score", justify="right")
    table.add_column("Match", style="cyan")
    for fname, score, line in results[:limit]:
        table.add_row(fname, f"{score:.2f}", line[:100])
    console.print(table)


def _search_file(path: Path, query: str, results: list) -> None:
    """Keyword search within a file."""
    keywords = query.lower().split()
    try:
        text = path.read_text(encoding="utf-8")
    except Exception:
        return
    for line in text.splitlines():
        lower = line.lower()
        matched = sum(1 for k in keywords if k in lower)
        if matched > 0:
            score = matched / len(keywords)
            results.append((path.name, score, line.strip()))


@memory_app.command("write")
def memory_write(
    key: str = typer.Argument(..., help="Memory key/label"),
    value: str = typer.Argument(..., help="Memory content"),
    workspace: str = typer.Option("", "--workspace", "-w", help="Workspace"),
) -> None:
    """Write a fact to workspace `memory.md` (upsert)."""
    from intent_claw.memory.doc import MarkdownDoc

    ws = _resolve_ws(workspace)
    mem_file = _memory_layout(ws).memory_path

    if mem_file.exists():
        text = mem_file.read_text(encoding="utf-8")
    else:
        text = "# Memory\n\n"
        mem_file.parent.mkdir(parents=True, exist_ok=True)

    doc = MarkdownDoc.parse(text)
    doc.set(key, value)
    mem_file.write_text(doc.render(), encoding="utf-8")
    console.print(f"[green]Written to {mem_file}[/green]")


@memory_app.command("list")
def memory_list(
    workspace: str = typer.Option("", "--workspace", "-w", help="Workspace"),
) -> None:
    """List all memory files in the workspace."""
    ws = _resolve_ws(workspace)
    layout = _memory_layout(ws)
    files = []
    if layout.memory_path.exists():
        files.append(layout.memory_path)
    if layout.history_path.exists():
        files.append(layout.history_path)

    if not files:
        console.print("[dim]No memory files found.[/dim]")
        return

    table = Table(title="Memory Files", show_header=True)
    table.add_column("File", style="cyan")
    table.add_column("Size", justify="right")
    for f in files:
        size = f.stat().st_size
        table.add_row(str(f.relative_to(ws)), f"{size:,} B")
    console.print(table)


@memory_app.command("history")
def memory_history(
    workspace: str = typer.Option("", "--workspace", "-w", help="Workspace"),
    limit: int = typer.Option(30, "--limit", "-n", help="Lines to show"),
) -> None:
    """Show workspace `history.md` (recent entries)."""
    ws = _resolve_ws(workspace)
    history_file = _memory_layout(ws).history_path
    if history_file.exists():
        lines = history_file.read_text(encoding="utf-8").splitlines()
        tail = lines[-limit:] if len(lines) > limit else lines
        console.print(Panel("\n".join(tail), title=str(history_file), border_style="dim"))
        return
    console.print("[dim]No history.md found.[/dim]")
