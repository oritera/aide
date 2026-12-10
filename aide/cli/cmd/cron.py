"""aide cron — Cron job management subcommands.

- list   — list cron jobs for a workspace
- add    — register a new cron job
- remove — delete a cron job
- show   — show cron job details
"""

from __future__ import annotations

import uuid
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

cron_app = typer.Typer(name="cron", help="Cron job management")

console = Console()


def _init_db() -> None:
    from intent_claw.store import init_global_db
    init_global_db()


@cron_app.command("list")
def cron_list(
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
) -> None:
    """List cron jobs for the workspace."""
    _init_db()
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_path
    from intent_claw.cron.store import CronStore

    ws = str(resolve_workspace_path(auto_detect_workspace(workspace or "")))
    jobs = CronStore().load_all()
    filtered = [j for j in jobs if j.workspace == ws]

    if not filtered:
        console.print("[dim]No cron jobs found.[/dim]")
        return

    table = Table(title="Cron Jobs", show_header=True)
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Name", style="bold")
    table.add_column("Cron Expr", style="yellow")
    table.add_column("Prompt", max_width=40)
    table.add_column("Created At", style="dim")

    for j in filtered:
        prompt_short = j.prompt[:37] + "..." if len(j.prompt) > 40 else j.prompt
        # Truncate timestamp to YYYY-MM-DD HH:MM
        created = j.created_at[:16].replace("T", " ") if j.created_at else ""
        table.add_row(j.id, j.name, j.cron_expr, prompt_short, created)

    console.print(table)


@cron_app.command("add")
def cron_add(
    expr: str = typer.Argument(..., help="Cron expression (e.g. '0 9 * * *')"),
    prompt: str = typer.Argument(..., help="Prompt to execute"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    name: str = typer.Option("", "--name", "-n", help="Job name"),
) -> None:
    """Register a new cron job (loaded on next gateway start)."""
    _init_db()
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_path
    from intent_claw.cron.store import CronStore

    ws = str(resolve_workspace_path(auto_detect_workspace(workspace or "")))
    job_id = str(uuid.uuid4())[:8]
    CronStore().save(job_id, expr, prompt, name, workspace=ws)

    console.print(f"[green]Cron job created:[/green] {job_id}")
    console.print(f"  Name:  {name or '(unnamed)'}")
    console.print(f"  Cron:  {expr}")
    console.print(f"  Prompt: {prompt}")


@cron_app.command("remove")
def cron_remove(
    job_id: str = typer.Argument(..., help="Cron job ID"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
) -> None:
    """Delete a cron job."""
    _init_db()
    from intent_claw.cron.store import CronStore

    store = CronStore()

    # Verify it exists
    jobs = store.load_all()
    match = [j for j in jobs if j.id == job_id]
    if not match:
        console.print(f"[red]Cron job '{job_id}' not found.[/red]")
        raise typer.Exit(1)

    if not force:
        confirm = typer.confirm(f"Delete cron job '{job_id}' ({match[0].name or 'unnamed'})?")
        if not confirm:
            console.print("[dim]Cancelled.[/dim]")
            return

    store.delete(job_id)
    console.print(f"[green]Deleted cron job: {job_id}[/green]")


@cron_app.command("show")
def cron_show(
    job_id: str = typer.Argument(..., help="Cron job ID"),
) -> None:
    """Show cron job details."""
    _init_db()
    from intent_claw.cron.store import CronStore

    jobs = CronStore().load_all()
    match = [j for j in jobs if j.id == job_id]
    if not match:
        console.print(f"[red]Cron job '{job_id}' not found.[/red]")
        raise typer.Exit(1)

    j = match[0]
    console.print(f"[bold cyan]Cron Job: {j.id}[/bold cyan]")
    console.print(f"  Name:       {j.name or '(unnamed)'}")
    console.print(f"  Cron Expr:  {j.cron_expr}")
    console.print(f"  Workspace:  {j.workspace}")
    console.print(f"  Created At: {j.created_at}")
    console.print()
    console.print("[bold]Prompt:[/bold]")
    console.print(j.prompt)
