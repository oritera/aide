"""aide connector — Connector management subcommands.

- list    — list discovered connectors
- run     — manually trigger a connector
- jobs    — list connector job history
- results — show results for a specific job
"""

import asyncio
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

connector_app = typer.Typer(name="connector", help="Connector management")

console = Console()


def _attach_live_logger(event_bus) -> None:  # noqa: ANN001
    """Subscribe to EventBus events and print real-time AI activity to stderr."""
    from intent_core.models import (
        TextPartEvent,
        ToolCallPartEvent,
        ConversationTurnStartEvent,
        ConversationTurnCompleteEvent,
    )

    def _on_event(event) -> None:  # noqa: ANN001
        if isinstance(event, ConversationTurnStartEvent):
            _err(f"\n[turn] {event.agent_name}")
        elif isinstance(event, TextPartEvent):
            # Stream text deltas without newline
            sys.stderr.write(event.content)
            sys.stderr.flush()
        elif isinstance(event, ToolCallPartEvent):
            _err(f"\n  [tool] {event.tool_name}")
        elif isinstance(event, ConversationTurnCompleteEvent):
            usage = event.total_usage or {}
            tokens = usage.get("total_tokens", "")
            cost = usage.get("total_cost_usd", "")
            parts = []
            if tokens:
                parts.append(f"{tokens} tokens")
            if cost:
                parts.append(f"${cost:.4f}")
            suffix = f" ({', '.join(parts)})" if parts else ""
            _err(f"\n[done]{suffix}\n")

    event_bus.subscribe_all(_on_event)


def _err(msg: str) -> None:
    sys.stderr.write(msg)
    sys.stderr.flush()


@connector_app.command("list")
def connector_list(
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
) -> None:
    """List discovered connectors in the workspace."""
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_path
    from aide.cli.cmd._workspace import resolve_workspace_data_root
    from intent_claw.connector.loader import ConnectorLoader

    ws = resolve_workspace_path(auto_detect_workspace(workspace or ""))
    config_root = resolve_workspace_data_root(str(ws))
    config_root.mkdir(parents=True, exist_ok=True)
    loader = ConnectorLoader(config_root)
    loader.discover()

    infos = loader.list_connectors()
    if not infos:
        console.print("[dim]No connectors found.[/dim]")
        return

    table = Table(title="Connectors", show_header=True)
    table.add_column("Name", style="cyan")
    table.add_column("Description")
    table.add_column("Mode")
    table.add_column("Enabled", style="green")

    for c in infos:
        table.add_row(
            c.name, c.description, c.mode, str(c.enabled),
        )

    console.print(table)


@connector_app.command("run")
def connector_run(
    name: str = typer.Argument(..., help="Connector name"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    model: str | None = typer.Option(
        None, "--model", "-m", help="Model name"
    ),
) -> None:
    """Manually trigger a connector (fetch + batch execute)."""
    from aide.cli.cmd._bootstrap import bootstrap_workspace
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_path
    from intent_claw.connector.manager import ConnectorManager
    from intent_claw.session.index_sink import SessionIndexSink
    from intent_claw.store import init_workspace_db

    ws = resolve_workspace_path(auto_detect_workspace(workspace or ""))
    ws.mkdir(parents=True, exist_ok=True)

    async def _run() -> None:
        ctx = bootstrap_workspace(str(ws), model)
        init_workspace_db(ctx.data_root)

        # Pre-connect the executor early, before workspace/connector
        # infrastructure is running — avoids subprocess I/O contention
        # on Windows ProactorEventLoop.
        if ctx.executor is not None and hasattr(ctx.executor, 'connect'):
            await ctx.executor.connect()

        recorder = SessionIndexSink(ctx.data_root)
        _attach_live_logger(ctx.event_bus)

        from intent_claw.hooks import load_hooks
        hooks = load_hooks(ctx.config_root or ctx.data_root)

        mgr = ConnectorManager(
            resource_root=ctx.config_root or ctx.data_root,
            event_bus=ctx.event_bus,
            gateway=ctx.gateway,
            cron_scheduler=ctx.cron_scheduler,
            data_root=ctx.data_root,
            wm=ctx.workspace_manager,
            hooks=hooks,
        )
        await mgr.start()

        # Trigger
        console.print(f"[bold]Triggering connector '{name}'...[/bold]")
        job = await mgr.trigger(name, workspace=ctx.workspace_name)
        console.print(f"[bold]Running batch (job: {job.id})...[/bold]")

        # Wait for the underlying task to actually complete (including on_complete)
        task = mgr._job_tasks.get(job.id)
        if task is not None:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

        # Summary
        info = mgr.get_job(job.id)
        console.print()
        console.print(f"[bold]Job {info.id} — {info.status}[/bold]")
        console.print(f"  Total:     {info.total_events}")
        console.print(f"  Succeeded: {info.completed_events - info.failed_events}")
        console.print(f"  Failed:    {info.failed_events}")

        await mgr.stop()
        recorder.stop()
        await ctx.workspace_manager.stop()
        await ctx.executor.disconnect()

    asyncio.run(_run())


@connector_app.command("jobs")
def connector_jobs(
    name: str | None = typer.Argument(None, help="Filter by connector name"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    status: str | None = typer.Option(
        None, "--status", "-s", help="Filter by status"
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Max rows"),
    all_workspaces: bool = typer.Option(
        False, "--all", "-a", help="Show jobs from all workspaces"
    ),
) -> None:
    """List connector job history."""
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_path
    from intent_claw.store import init_global_db
    from intent_claw.connector.store import ConnectorStore

    ws = resolve_workspace_path(auto_detect_workspace(workspace or ""))
    ws.mkdir(parents=True, exist_ok=True)
    init_global_db()
    store = ConnectorStore(ws)
    rows = store.list_jobs(connector_name=name, status=status, limit=limit)

    # Filter by workspace unless --all
    if not all_workspaces:
        ws_str = str(ws)
        rows = [r for r in rows if r.workspace == ws_str]

    if not rows:
        console.print("[dim]No jobs found.[/dim]")
        return

    table = Table(title="Connector Jobs", show_header=True)
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Connector", style="bold")
    table.add_column("Status")
    table.add_column("Trigger")
    table.add_column("Events", justify="right")
    table.add_column("Created At", style="dim")

    for r in rows:
        events_str = f"{r.completed_events}/{r.total_events}"
        if r.failed_events:
            events_str += f" ({r.failed_events} failed)"
        table.add_row(
            r.id, r.connector_name, r.status, r.trigger,
            events_str, r.created_at,
        )

    console.print(table)


@connector_app.command("results")
def connector_results(
    job_id: str = typer.Argument(..., help="Job ID"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    limit: int = typer.Option(50, "--limit", "-n", help="Max rows"),
) -> None:
    """Show results for a specific connector job."""
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_path
    from intent_claw.store import init_global_db, init_workspace_db
    from intent_claw.connector.store import ConnectorStore

    ws = resolve_workspace_path(auto_detect_workspace(workspace or ""))
    ws.mkdir(parents=True, exist_ok=True)
    init_global_db()
    init_workspace_db(ws)
    store = ConnectorStore(ws)

    # Verify job exists
    job = store.load_job(job_id)
    if job is None:
        console.print(f"[red]Job '{job_id}' not found.[/red]")
        raise typer.Exit(1)

    console.print(f"[bold cyan]Job: {job.id}[/bold cyan]")
    console.print(f"  Connector: {job.connector_name}")
    console.print(f"  Status:    {job.status}")
    console.print(f"  Trigger:   {job.trigger}")
    console.print()

    results = store.load_results(job_id, limit=limit)
    if not results:
        console.print("[dim]No results found.[/dim]")
        return

    table = Table(title="Event Results", show_header=True)
    table.add_column("Index", justify="right")
    table.add_column("Key", style="cyan")
    table.add_column("Status")
    table.add_column("Duration (ms)", justify="right")
    table.add_column("Error", style="red", max_width=40)

    for r in results:
        table.add_row(
            str(r.index), r.key, r.status,
            str(r.duration_ms), r.error or "",
        )

    console.print(table)
