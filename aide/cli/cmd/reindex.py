"""Reindex command — rebuild derived session and task indexes."""

from rich.console import Console

from aide.cli.cmd.session import rebuild_session_index
from aide.cli.cmd.task import rebuild_task_index


def reindex_command(workspace: str) -> None:
    """Rebuild derived session and task indexes from canonical workspace files."""
    from aide.cli.cmd._workspace import auto_detect_workspace

    console = Console()
    workspace = auto_detect_workspace(workspace)
    session_stats = rebuild_session_index(workspace)
    task_stats = rebuild_task_index(workspace)

    console.print("[green]Workspace indexes rebuilt.[/green]")
    console.print("[bold]Sessions[/bold]")
    console.print(f"  scanned: {session_stats.scanned}")
    console.print(f"  created: {session_stats.created}")
    console.print(f"  updated: {session_stats.updated}")
    console.print(f"  skipped: {session_stats.skipped}")
    console.print(f"  errors:  {session_stats.errors}")
    console.print("[bold]Tasks[/bold]")
    console.print(f"  scanned: {task_stats.scanned}")
    console.print(f"  created: {task_stats.created}")
    console.print(f"  updated: {task_stats.updated}")
    console.print(f"  skipped: {task_stats.skipped}")
    console.print(f"  deleted: {task_stats.deleted}")
    console.print(f"  errors:  {task_stats.errors}")
