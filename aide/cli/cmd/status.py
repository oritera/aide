"""Status command — show Aide system overview."""

from pathlib import Path

from rich.console import Console


def status_command(workspace: str) -> None:
    """Show Aide system status: config, provider, channels, workspace."""
    from intent_config import ConfigManager
    from aide.cli.cmd._workspace import auto_detect_workspace, resolve_workspace_data_root
    from aide.cli.cmd._formatting import mask_api_key

    console = Console()
    cm = ConfigManager()
    cfg = cm.config

    # ── Config & workspace ──
    config_path = cm.find_config_file()
    workspace = auto_detect_workspace(workspace)
    ws = Path(workspace).expanduser()
    data_root = resolve_workspace_data_root(workspace)

    console.print("[bold]Aide Status[/bold]")
    console.print(
        f"  Config:      {config_path or '(default)'} "
        f"{'[green]OK[/green]' if config_path else '[yellow]X[/yellow]'}"
    )
    console.print(
        f"  Workspace:   {ws} "
        f"{'[green]OK[/green]' if ws.exists() else '[yellow]X[/yellow]'}"
    )

    # ── Provider ──
    provider = cfg.providers["default"]
    console.print()
    console.print("[bold]Provider:[/bold]")
    console.print("  Name:        default")
    console.print(f"  Provider:    {provider.provider}")
    console.print(f"  Model:       {provider.model}")
    api_display = mask_api_key(provider.api_key)
    has_key = len(provider.api_key) >= 10
    console.print(
        f"  API Key:     {api_display} "
        f"{'[green]OK[/green]' if has_key else '[yellow]X[/yellow]'}"
    )
    if cfg.executors:
        console.print("  Executors:   " + ", ".join(
            f"{name}->{executor.provider}" for name, executor in sorted(cfg.executors.items())
        ))

    # ── Channels ──
    console.print()
    console.print("[bold]Channels:[/bold]")
    channel_types = {ch.get("type", "") for ch in cfg.claw.channels}
    for name_ch, ch_type in [("DingTalk", "dingtalk"), ("Feishu", "feishu"), ("Telegram", "telegram"), ("GitHub", "github")]:
        ok = ch_type in channel_types
        tag = "[green]configured[/green]" if ok else "[dim]not configured[/dim]"
        console.print(f"  {name_ch:<12} {tag}")

    # ── Workspace stats ──
    console.print()
    console.print("[bold]Workspace:[/bold]")
    if not ws.exists():
        console.print("  [dim](workspace directory does not exist)[/dim]")
    else:
        from intent_claw.session.index import SessionIndexStore

        session_count = SessionIndexStore(data_root).count_sessions()
        console.print(f"  Sessions:    {session_count}")

        # Connectors (*.py)
        conn_dir = ws / "connectors"
        conn_count = len([
            f for f in conn_dir.iterdir()
            if f.suffix == ".py" and not f.name.startswith("_")
        ]) if conn_dir.exists() else 0
        console.print(f"  Connectors:  {conn_count}")

        # Cron jobs
        try:
            from intent_claw.store import init_global_db
            from intent_claw.cron.store import CronStore
            init_global_db()
            cron_jobs = CronStore().load_all()
            ws_str = str(ws)
            cron_count = sum(1 for j in cron_jobs if j.workspace == ws_str)
        except Exception:
            cron_count = 0
        console.print(f"  Cron Jobs:   {cron_count}")

        # Memory
        from intent_claw.workspace.layout import workspace_layout

        mem_path = workspace_layout(data_root).memory_path
        if mem_path.exists():
            size = mem_path.stat().st_size
            if size >= 1024:
                console.print(f"  Memory:      memory.md ({size / 1024:.1f} KB)")
            else:
                console.print(f"  Memory:      memory.md ({size} B)")
        else:
            console.print("  Memory:      [dim](none)[/dim]")

    # ── Resource Catalog ──
    try:
        from aide.cli.cmd._bootstrap import init_platform, ensure_workspace_registered

        pctx = init_platform(need_executor=False)
        ws_name, _ = ensure_workspace_registered(workspace, pctx.workspace_manager)
        catalog = pctx.workspace_manager.get_catalog()

        patterns = getattr(catalog, "patterns", [])
        skills = getattr(catalog, "skills", [])
        tasks = getattr(catalog, "tasks", [])

        console.print()
        console.print("[bold]Catalog:[/bold]")
        if patterns:
            names = ", ".join(getattr(p, "name", str(p)) for p in patterns)
            console.print(f"  Patterns:    {names}")
        if skills:
            names = ", ".join(getattr(s, "name", str(s)) for s in skills)
            console.print(f"  Skills:      {names}")
        if tasks:
            names = ", ".join(getattr(t, "name", str(t)) for t in tasks)
            console.print(f"  Tasks:       {names}")
    except Exception:
        pass
