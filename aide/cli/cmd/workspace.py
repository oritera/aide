"""Workspace management sub-app — init, attach, list, update, delete, etc."""

import asyncio
import json
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from intent_config.paths import (
    AIDE_CONFIG_FILENAME,
    AIDE_DEFAULT_DATA_ROOT,
    AIDE_HOME_DIR,
    AIDE_WORKSPACE_DIRNAME,
)

from aide.cli.cmd.channel import workspace_channel_app

if TYPE_CHECKING:
    from intent_claw.workspace.store import WorkspaceRecord


workspace_app = typer.Typer(
    name="workspace", help="Workspace management and single-workspace runtime"
)
workspace_app.add_typer(workspace_channel_app, name="channel")

# ── workspace config sub-group ──────────────────────────────────────

_ws_config_app = typer.Typer(
    name="config",
    help=f"Workspace-local configuration ({AIDE_WORKSPACE_DIRNAME}/{AIDE_CONFIG_FILENAME})",
)
workspace_app.add_typer(_ws_config_app, name="config")


@_ws_config_app.callback(invoke_without_command=True)
def ws_config_show(ctx: typer.Context) -> None:
    """Show workspace-local config (default when no subcommand)."""
    if ctx.invoked_subcommand is not None:
        return
    from aide.cli.cmd._workspace import find_workspace_root

    root = find_workspace_root()
    if root is None:
        print(f"Not inside a workspace (no {AIDE_WORKSPACE_DIRNAME}/ found).")
        raise typer.Exit(1)
    cfg = root / AIDE_WORKSPACE_DIRNAME / AIDE_CONFIG_FILENAME
    if not cfg.exists():
        print(f"No workspace config at {cfg}")
        print("Using global config. Run 'aide workspace config init' to create one.")
        return
    print(cfg.read_text(encoding="utf-8"))


@_ws_config_app.command("init")
def ws_config_init() -> None:
    """Create workspace-local config (.aide/aide.yaml) interactively."""
    import yaml
    from aide.cli.cmd._workspace import find_workspace_root
    from aide.cli.cmd.config import _interactive_config_wizard

    root = find_workspace_root()
    if root is None:
        print("Not inside a workspace. Run 'aide workspace new' first.")
        raise typer.Exit(1)

    cfg_path = root / AIDE_WORKSPACE_DIRNAME / AIDE_CONFIG_FILENAME
    if cfg_path.exists():
        if not typer.confirm(f"{cfg_path} already exists. Overwrite?"):
            raise typer.Exit(0)

    config = _interactive_config_wizard()

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        yaml.dump(
            config, f, default_flow_style=False, allow_unicode=True, sort_keys=False
        )
    print(f"Written to {cfg_path}")


@_ws_config_app.command("set")
def ws_config_set(
    key_value: str = typer.Argument(..., help="key=value (dot-separated path)"),
) -> None:
    """Set a value in workspace-local config."""
    import yaml
    from aide.cli.cmd._workspace import find_workspace_root

    root = find_workspace_root()
    if root is None:
        print("Not inside a workspace.")
        raise typer.Exit(1)

    if "=" not in key_value:
        print("Invalid format. Use: aide workspace config set key=value")
        raise typer.Exit(1)

    key, value = key_value.split("=", 1)
    parts = key.strip().split(".")

    cfg_path = root / AIDE_WORKSPACE_DIRNAME / AIDE_CONFIG_FILENAME
    if cfg_path.exists():
        with open(cfg_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    else:
        data = {}

    node = data
    for part in parts[:-1]:
        if part not in node or not isinstance(node[part], dict):
            node[part] = {}
        node = node[part]

    # Simple type coercion
    raw = value
    if raw.lower() in ("true", "yes"):
        node[parts[-1]] = True
    elif raw.lower() in ("false", "no"):
        node[parts[-1]] = False
    else:
        try:
            node[parts[-1]] = int(raw)
        except ValueError:
            node[parts[-1]] = raw

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg_path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, default_flow_style=False, allow_unicode=True)
    print(f"Set {key} = {value} in {cfg_path}")


# ── end workspace config ────────────────────────────────────────────


def _print_github_setup(mgr: object) -> None:
    """Print GitHub integration results if GitHub was auto-detected."""
    setup = getattr(mgr, "_last_github_setup", None)
    if not setup:
        return

    print()
    print("  GitHub integration:")
    print(f"    + {setup['connector']}")
    if setup.get("agents_md"):
        print(f"    + {setup['agents_md']}")

    env_hints = setup.get("env_hints", {})
    if env_hints:
        print()
        print("  Environment variables needed:")
        max_key = max(len(k) for k in env_hints)
        for key, hint in env_hints.items():
            print(f"    {key:<{max_key}}  {hint}")

    print()
    print("  To disable: aide config --set claw.github=false")


def _workspace_create_kwargs(
    name: str = "",
    template: str = "",
    description: str = "",
    executor: str = "",
    skills: str = "",
    patterns: str = "",
    connectors: str = "",
    tools: str = "",
) -> tuple[str, dict]:
    kwargs: dict = {}
    if template:
        kwargs["template"] = template
    if description:
        kwargs["description"] = description
    if executor:
        kwargs["executor"] = executor
    for key, csv in {
        "skills": skills,
        "patterns": patterns,
        "connectors": connectors,
        "tools": tools,
    }.items():
        parsed = _csv_to_list(csv or None)
        if parsed:
            kwargs[key] = parsed
    return name, kwargs


def _workspace_manager():
    from aide.cli.cmd._bootstrap import init_platform

    return init_platform(need_executor=False).workspace_manager


@workspace_app.command("attach")
def ws_attach(
    path: str = typer.Argument(".", help="Project directory (default: cwd)"),
    name: str = typer.Option(
        "", "--name", "-n", help="Workspace name (default: dir name)"
    ),
    template: str = typer.Option("", "--template", "-t", help="Workspace template"),
    description: str = typer.Option(
        "", "--description", "-d", help="Workspace description"
    ),
    executor: str = typer.Option(
        "", "--executor", "-e", help="Named executor from config.executors"
    ),
    skills: str = typer.Option("", "--skills", help="Comma-separated skill names"),
    patterns: str = typer.Option(
        "", "--patterns", help="Comma-separated pattern names"
    ),
    connectors: str = typer.Option(
        "", "--connectors", help="Comma-separated connector names"
    ),
    tools: str = typer.Option(
        "", "--tools", help="Comma-separated namespace/toolset keys"
    ),
) -> None:
    """Attach an AI workspace to an existing project/git repo."""
    target = Path(path).expanduser().resolve()
    intent_dir = target / AIDE_WORKSPACE_DIRNAME
    if intent_dir.exists():
        print(f"{AIDE_WORKSPACE_DIRNAME}/ already exists in {target}")
        raise typer.Exit(1)
    if not target.exists():
        print(f"Directory does not exist: {target}")
        raise typer.Exit(1)

    preferred_name, kwargs = _workspace_create_kwargs(
        name=name,
        template=template,
        description=description,
        executor=executor,
        skills=skills,
        patterns=patterns,
        connectors=connectors,
        tools=tools,
    )
    ws_name = preferred_name or target.name
    mgr = _workspace_manager()

    try:
        mgr.attach_workspace(str(target), name=ws_name, **kwargs)
    except ValueError as exc:
        print(f"Error: {exc}")
        raise typer.Exit(1)

    print(f"Workspace '{ws_name}' attached at {intent_dir}")
    _print_github_setup(mgr)


@workspace_app.command("new")
def ws_new(
    ws_name: str = typer.Argument(
        "", help="Workspace name. Omit to initialize the current directory."
    ),
    path: str = typer.Option(
        ".", help="Parent directory for named workspaces (default: cwd)"
    ),
    name: str = typer.Option(
        "", "--name", "-n", help="Workspace name override for current-directory mode"
    ),
    template: str = typer.Option("", "--template", "-t", help="Workspace template"),
    description: str = typer.Option(
        "", "--description", "-d", help="Workspace description"
    ),
    executor: str = typer.Option(
        "", "--executor", "-e", help="Named executor from config.executors"
    ),
    skills: str = typer.Option("", "--skills", help="Comma-separated skill names"),
    patterns: str = typer.Option(
        "", "--patterns", help="Comma-separated pattern names"
    ),
    connectors: str = typer.Option(
        "", "--connectors", help="Comma-separated connector names"
    ),
    tools: str = typer.Option(
        "", "--tools", help="Comma-separated namespace/toolset keys"
    ),
) -> None:
    """Initialize the current directory, or create a new standalone workspace."""
    preferred_name, kwargs = _workspace_create_kwargs(
        name=name,
        template=template,
        description=description,
        executor=executor,
        skills=skills,
        patterns=patterns,
        connectors=connectors,
        tools=tools,
    )

    mgr = _workspace_manager()

    if not ws_name:
        target = Path.cwd().resolve()
        requested_path = Path(path).expanduser().resolve()
        if requested_path != target:
            print(
                "Error: 'aide workspace new' without a name only initializes the current directory. "
                "Use 'aide workspace attach <path>' for an existing directory."
            )
            raise typer.Exit(1)
        if (target / AIDE_WORKSPACE_DIRNAME).is_dir():
            print(f"Already initialized: {target / AIDE_WORKSPACE_DIRNAME}")
            raise typer.Exit(0)

        target_name = preferred_name or target.name
        try:
            mgr.attach_workspace(str(target), name=target_name, **kwargs)
        except ValueError as exc:
            print(f"Error: {exc}")
            raise typer.Exit(1)

        print(f"Workspace '{target_name}' initialized at {target}")
        _print_github_setup(mgr)
        return

    parent = Path(path).expanduser().resolve()
    target = parent / ws_name
    if target.exists():
        print(f"Directory already exists: {target}")
        raise typer.Exit(1)

    target.mkdir(parents=True)
    init_result = subprocess.run(
        ["git", "init"], cwd=str(target), capture_output=True, text=True
    )
    if init_result.returncode != 0:
        print(init_result.stderr.strip() or f"git init failed: {target}")
        raise typer.Exit(1)
    commit_result = subprocess.run(
        ["git", "commit", "--allow-empty", "-m", "initial"],
        cwd=str(target),
        capture_output=True,
        text=True,
    )
    if commit_result.returncode != 0:
        print(commit_result.stderr.strip() or f"initial git commit failed: {target}")
        raise typer.Exit(1)

    try:
        mgr.attach_workspace(str(target), name=ws_name, **kwargs)
    except ValueError as exc:
        print(f"Error: {exc}")
        raise typer.Exit(1)

    print(f"Workspace '{ws_name}' created at {target}")
    _print_github_setup(mgr)


@workspace_app.command("list")
def ws_list() -> None:
    """List all registered workspaces."""
    from rich.console import Console
    from rich.table import Table
    from aide.cli.cmd._formatting import fmt_tokens

    console = Console()

    registered: dict[str, "WorkspaceRecord"] = {}
    try:
        from intent_claw.store import init_global_db
        from intent_claw.workspace.store import WorkspaceStore

        init_global_db()
        store = WorkspaceStore()
        for rec in store.list_all():
            registered[rec.name] = rec
    except Exception:
        pass

    all_names: list[str] = sorted(registered.keys())

    if not all_names:
        console.print("[dim]No workspaces found.[/dim]")
        return

    table = Table(title="Workspaces", show_header=True)
    table.add_column("Name", style="cyan", no_wrap=True)
    table.add_column("Project Root")
    table.add_column("Description")
    table.add_column("Executor", style="magenta")
    table.add_column("Skills", justify="right")
    table.add_column("Connectors", justify="right")
    table.add_column("Enabled", justify="center")
    table.add_column("Created At", style="dim")

    for ws_name in all_names:
        rec = registered[ws_name]
        resources = _workspace_resource_dict(rec)
        table.add_row(
            ws_name,
            rec.project_root or "[dim]-[/dim]",
            rec.description or "",
            rec.executor or "[dim]default[/dim]",
            str(len(resources["skills"])),
            str(len(resources["connectors"])),
            "[green]Yes[/green]" if rec.enabled else "[dim]No[/dim]",
            rec.created_at[:10] if rec.created_at else "",
        )

    console.print(table)


@workspace_app.command("default")
def ws_default(
    path: str = typer.Argument(None, help="Workspace path to set as default"),
) -> None:
    """Set or show the default workspace in aide.yaml."""
    import yaml
    from intent_config import ConfigManager

    cm = ConfigManager()
    config_path = cm.find_config_file()

    if path is None:
        print(f"Default workspace: {cm.config.claw.workspace}")
        return

    resolved = str(Path(path).expanduser())

    if config_path is None:
        config_path = AIDE_HOME_DIR / AIDE_CONFIG_FILENAME
        config_path.parent.mkdir(parents=True, exist_ok=True)
        data: dict = {}
    else:
        with open(config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

    data.setdefault("claw", {})["workspace"] = resolved
    data.pop("workspace", None)
    with open(config_path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, default_flow_style=False, allow_unicode=True)

    ConfigManager._config = None

    print(f"Default workspace set to: {resolved}")
    print(f"Config file: {config_path}")


@workspace_app.command("delete")
def ws_delete(
    name: str = typer.Argument(..., help="Workspace name"),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
) -> None:
    """Delete a registered workspace."""
    store = _get_store()
    rec = store.get(name)
    if rec is None:
        print(f"Workspace not found: {name}")
        raise typer.Exit(1)

    if not force:
        confirm = (
            input(f"Delete workspace '{name}' at {rec.project_root}? [y/N] ")
            .strip()
            .lower()
        )
        if confirm not in ("y", "yes"):
            print("Cancelled.")
            return

    from aide.cli.cmd._bootstrap import init_platform

    pctx = init_platform(need_executor=False)
    asyncio.run(pctx.workspace_manager.delete_workspace(name))
    print(f"Workspace '{name}' deleted.")


@workspace_app.command("update")
def ws_update(
    name: str = typer.Argument(..., help="Workspace name"),
    description: str = typer.Option(
        None, "--description", "-d", help="New description"
    ),
    template: str = typer.Option(None, "--template", "-t", help="Template name"),
    executor: str = typer.Option(
        None, "--executor", "-e", help="Named executor from config.executors"
    ),
    skills: str = typer.Option(None, "--skills", help="Comma-separated skill names"),
    patterns: str = typer.Option(
        None, "--patterns", help="Comma-separated pattern names"
    ),
    tools: str = typer.Option(
        None, "--tools", help="Comma-separated namespace/toolset keys"
    ),
    connectors: str = typer.Option(
        None, "--connectors", help="Comma-separated connector names"
    ),
    resource_mode: str = typer.Option(
        "merge", "--resource-mode", help="merge|replace|remove"
    ),
    channels: str = typer.Option(
        None,
        "--channels",
        help='JSON array of channel configs, e.g. \'[{"type":"dingtalk","client_id":"..."}]\'',
    ),
) -> None:
    """Update workspace configuration and resources."""
    from aide.cli.cmd._bootstrap import init_platform

    pctx = init_platform(need_executor=False)
    mgr = pctx.workspace_manager

    current = mgr.get_workspace(name)
    if current is None:
        print(f"Workspace not found: {name}")
        raise typer.Exit(1)

    kwargs: dict = {}
    if description is not None:
        kwargs["description"] = description
    if template is not None:
        kwargs["template"] = template
    if executor is not None:
        kwargs["executor"] = executor
    if channels is not None:
        kwargs["channels"] = json.loads(channels)

    # Resource lists with merge/replace/remove support
    def _merge_resource_list(
        current: list[str], incoming: list[str], mode: str
    ) -> list[str]:
        if mode == "replace":
            return incoming
        if mode == "merge":
            return current + [item for item in incoming if item not in current]
        if mode == "remove":
            return [item for item in current if item not in incoming]
        raise ValueError(f"Unsupported resource_mode '{mode}'")

    for key, csv_value in {
        "skills": skills,
        "patterns": patterns,
        "tools": tools,
        "connectors": connectors,
    }.items():
        incoming = _csv_to_list(csv_value)
        if incoming is None:
            continue
        current_list = list(getattr(current, key, []))
        kwargs[key] = _merge_resource_list(current_list, incoming, resource_mode)

    if not kwargs:
        print("No changes specified.")
        return

    updated = mgr.update_workspace(name, **kwargs)
    if updated is None:
        print(f"Workspace not found: {name}")
        raise typer.Exit(1)

    print(f"Updated workspace '{updated.name}':")
    if description is not None:
        print(f"  description: {updated.description}")
    for key in ("skills", "patterns", "tools", "connectors"):
        if locals().get(key) is not None:
            print(f"  {key}: {list(getattr(updated, key, []))}")


@workspace_app.command("status")
def ws_status(
    name: str = typer.Argument(..., help="Workspace name"),
    json_out: bool = typer.Option(False, "--json", help="JSON output"),
) -> None:
    """Show detailed workspace status including resources and bindings."""
    from rich.console import Console

    console = Console()
    store = _get_store()
    rec = store.get(name)
    if rec is None:
        console.print(f"[red]Workspace not found: {name}[/red]")
        raise typer.Exit(1)

    status = None
    pctx = None
    try:
        from aide.cli.cmd._bootstrap import init_platform

        pctx = init_platform(need_executor=False)
        status = pctx.workspace_manager.get_status(name)
    except Exception:
        status = None

    if json_out:
        resources = _workspace_resource_dict(rec)
        data = {
            "name": rec.name,
            "project_root": rec.project_root,
            "description": rec.description,
            "template": rec.template,
            "executor": rec.executor,
            "enabled": rec.enabled,
            **resources,
            "tools": [],
            "channels": _json_list(rec.channels),
            "bindings": _json_list(rec.bindings),
            "created_at": rec.created_at,
            "updated_at": rec.updated_at,
            "runtime": (
                status.runtime.model_dump() if status and status.runtime else None
            ),
            "loop_running": status.loop_running if status else False,
            "event_subscriptions_active": (
                status.event_subscriptions_active if status else False
            ),
            "cron_job_ids": status.cron_job_ids if status else [],
        }
        print(json.dumps(data, indent=2, ensure_ascii=False))
        return

    console.print(f"[bold]Workspace: {name}[/bold]")
    console.print(f"  Project Root:  {rec.project_root or '(none)'}")
    console.print(f"  Description:   {rec.description or '(none)'}")
    console.print(f"  Template:      {rec.template or '(none)'}")
    console.print(f"  Executor:      {rec.executor or '(default)'}")
    console.print(f"  Enabled:       {rec.enabled}")
    console.print(f"  Loop Running:  {status.loop_running if status else False}")
    console.print(f"  Created:       {rec.created_at}")
    console.print(f"  Updated:       {rec.updated_at}")
    if status is not None:
        console.print(f"  Cron Jobs:     {len(status.cron_job_ids)}")
        console.print(f"  Event Bus:     {status.event_subscriptions_active}")

    if status is not None and status.runtime is not None:
        runtime = status.runtime
        console.print("\n[bold]Runtime[/bold]")
        console.print(f"  Mode:     {runtime.mode}")
        console.print(f"  PID:      {runtime.pid or '(unknown)'}")
        if runtime.host or runtime.port is not None:
            host = runtime.host or "127.0.0.1"
            port_value = runtime.port if runtime.port is not None else "(unknown)"
            console.print(f"  API:      http://{host}:{port_value}")
        if runtime.started_at:
            console.print(f"  Started:  {runtime.started_at}")
    else:
        console.print("\n[bold]Runtime[/bold]")
        console.print("  Mode:     not running")

    # Heartbeat
    hb_enabled = getattr(rec, "heartbeat_enabled", None)
    hb_cron = getattr(rec, "heartbeat_cron", None)
    if hb_enabled is not None or hb_cron is not None:
        console.print(f"\n[bold]Heartbeat[/bold]")
        console.print(f"  Enabled:  {hb_enabled}")
        console.print(f"  Cron:     {hb_cron or '(default)'}")

    # Resources
    resources = _workspace_resource_dict(rec)
    for label, field in [
        ("Skills", "skills"),
        ("Patterns", "patterns"),
        ("Connectors", "connectors"),
        ("Tasks", "tasks"),
        ("Prompts", "prompts"),
        ("Memories", "memories"),
    ]:
        items = resources[field]
        console.print(f"\n[bold]{label}[/bold] ({len(items)})")
        for item in items:
            console.print(f"  - {item}")

    # Workspace Channels
    ws_channels = _json_list(rec.channels)
    console.print(f"\n[bold]Channels[/bold] ({len(ws_channels)})")
    for ch in ws_channels:
        if isinstance(ch, dict):
            console.print(
                f"  - {ch.get('name', ch.get('type', '?'))} (type={ch.get('type', '?')})"
            )

    # Bindings
    bindings = _json_list(rec.bindings)
    console.print(f"\n[bold]Bindings[/bold] ({len(bindings)})")
    for b in bindings:
        if isinstance(b, dict):
            console.print(f"  - {b.get('channel', '?')} / {b.get('session_id', '?')}")

    # Event Triggers
    triggers = _json_list(getattr(rec, "event_triggers", "[]"))
    console.print(f"\n[bold]Event Triggers[/bold] ({len(triggers)})")
    for t in triggers:
        if isinstance(t, dict):
            console.print(
                f"  - {t.get('event_type', '?')} → task_id={t.get('task_id', '') or '(router/default)'}"
            )

    # Paths
    try:
        if pctx is None:
            from aide.cli.cmd._bootstrap import init_platform

            pctx = init_platform(need_executor=False)
        mgr = pctx.workspace_manager
        console.print(f"\n[bold]Paths[/bold]")
        console.print(f"  Config Root: {mgr.resolve_config_root(name)}")
        console.print(f"  Data Root:   {mgr.resolve_data_root(name)}")
    except Exception:
        pass


@workspace_app.command("sync")
def ws_sync(
    name: str = typer.Argument(..., help="Workspace name"),
) -> None:
    """Sync managed resources (skills, patterns, connectors, tools) into workspace."""
    from aide.cli.cmd._bootstrap import init_platform

    pctx = init_platform(need_executor=False)
    mgr = pctx.workspace_manager

    if mgr.get_workspace(name) is None:
        print(f"Workspace not found: {name}")
        raise typer.Exit(1)

    mgr.sync_workspace_resources(name)
    print(f"Resources synced for workspace '{name}'.")


@workspace_app.command("bind")
def ws_bind(
    workspace: str = typer.Argument(..., help="Workspace name"),
    channel: str = typer.Option(..., "--channel", "-c", help="Channel name"),
    session_id: str = typer.Option(..., "--session", "-s", help="Session ID"),
) -> None:
    """Bind a channel/session context to a workspace."""
    from aide.cli.cmd._bootstrap import init_platform

    pctx = init_platform(need_executor=False)
    mgr = pctx.workspace_manager

    try:
        info = mgr.bind_workspace(workspace, channel, session_id)
        print(f"Bound {channel}/{session_id} to workspace '{info.name}'.")
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}")
        raise typer.Exit(1)


@workspace_app.command("unbind")
def ws_unbind(
    channel: str = typer.Option(..., "--channel", "-c", help="Channel name"),
    session_id: str = typer.Option(..., "--session", "-s", help="Session ID"),
) -> None:
    """Remove a channel/session binding from its workspace."""
    from aide.cli.cmd._bootstrap import init_platform

    pctx = init_platform(need_executor=False)
    mgr = pctx.workspace_manager

    removed = mgr.unbind_workspace(channel, session_id)
    if not removed:
        print(f"{channel}/{session_id} is not bound to any workspace.")
        return
    print(f"Unbound {channel}/{session_id} from: {', '.join(sorted(removed))}")


@workspace_app.command("catalog")
def ws_catalog() -> None:
    """Show all available resources across the platform."""
    from rich.console import Console
    from rich.table import Table
    from aide.cli.cmd._bootstrap import init_platform

    console = Console()
    pctx = init_platform(need_executor=False)
    mgr = pctx.workspace_manager
    catalog = mgr.get_catalog()

    for label, items in [
        ("Skills", catalog.skills),
        ("Patterns", catalog.patterns),
        ("Connectors", catalog.connectors),
        ("Tools", catalog.tools),
    ]:
        if not items:
            continue
        table = Table(title=label, show_header=True)
        table.add_column("Name", style="cyan", no_wrap=True)
        table.add_column("Description")
        for item in items:
            table.add_row(
                getattr(item, "name", str(item)),
                getattr(item, "description", ""),
            )
        console.print(table)
        console.print()


async def _workspace_runtime_loop(
    workspace_ref: str,
    host: str,
    port: int,
) -> None:
    import uvicorn
    from aide.cli.cmd._bootstrap import SingleWorkspaceRuntime

    runtime = SingleWorkspaceRuntime.bootstrap(workspace_ref)
    runtime.configure_live_services(title="intent-claw workspace runtime")
    ctx = await runtime.start(host=host, port=port, live_services=True)
    server = uvicorn.Server(uvicorn.Config(runtime.fastapi_app, host=host, port=port))

    print(f"intent-claw workspace runtime | workspace: {ctx.workspace_name}")
    print(f"  project: {ctx.data_root.parent if ctx.config_root else ctx.data_root}")
    print(f"  api: http://{host}:{port}")

    try:
        await server.serve()
    finally:
        server.should_exit = True
        await runtime.shutdown()
        print("\nGoodbye.")


# ── Private helpers ──────────────────────────────────────────────────


def _json_list_len(json_str: str) -> int:
    try:
        lst = json.loads(json_str)
        return len(lst) if isinstance(lst, list) else 0
    except (json.JSONDecodeError, TypeError):
        return 0


def _json_list(json_str: str) -> list[str]:
    try:
        lst = json.loads(json_str)
        return lst if isinstance(lst, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _workspace_resource_dict(record: object) -> dict[str, list[str]]:
    """Decode the unified workspace resource binding column for CLI views."""
    from intent_claw.models.workspace import ResourceBindingSet, ResourceType

    empty = {field: [] for field in ResourceType.field_names()}
    raw = getattr(record, "resources_json", "{}")
    if not isinstance(raw, str) or not raw.strip():
        return empty
    try:
        return ResourceBindingSet.model_validate_json(raw).as_dict()
    except Exception:
        return empty


def _csv_to_list(value: str | None) -> list[str] | None:
    if value is None:
        return None
    return [s.strip() for s in value.split(",") if s.strip()]


def _get_store():
    from intent_claw.store import init_global_db
    from intent_claw.workspace.store import WorkspaceStore

    init_global_db()
    return WorkspaceStore()
