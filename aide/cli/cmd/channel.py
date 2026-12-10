"""aide channel — global and workspace-scoped channel management."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import typer
from rich.console import Console
from rich.syntax import Syntax
from rich.table import Table

from aide.cli.cmd._bootstrap import ensure_workspace_registered, init_platform

channel_app = typer.Typer(name="channel", help="Global channel management")
workspace_channel_app = typer.Typer(name="channel", help="Workspace-scoped channel management")

console = Console()


def _default_gateway_url() -> str:
    from intent_config import ConfigManager

    cfg = ConfigManager().config.claw.gateway
    host = cfg.host or "127.0.0.1"
    if host in {"0.0.0.0", "::"}:
        host = "127.0.0.1"
    return f"http://{host}:{cfg.port}"


def _gateway_url(value: str | None = None) -> str:
    candidate = (value or _default_gateway_url()).strip().rstrip("/")
    return candidate


def _probe_gateway(base_url: str, *, strict: bool = False) -> str | None:
    try:
        response = httpx.get(f"{base_url}/health", timeout=2.0)
        response.raise_for_status()
        return base_url
    except Exception as exc:
        if strict:
            console.print(f"[red]Gateway unavailable at {base_url}: {exc}[/red]")
            raise typer.Exit(1)
        return None


def _require_online_gateway(gateway_url: str | None) -> str:
    return _probe_gateway(_gateway_url(gateway_url), strict=True) or ""


def _maybe_online_gateway(gateway_url: str | None, *, strict_if_explicit: bool = False) -> str | None:
    base_url = _gateway_url(gateway_url)
    explicit = gateway_url is not None
    return _probe_gateway(base_url, strict=(explicit and strict_if_explicit))


def _json_object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise typer.BadParameter("channel config must be a JSON object")
    return {str(key): item for key, item in value.items()}


def _parse_json_object(raw: str) -> dict[str, Any]:
    try:
        return _json_object(json.loads(raw))
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"invalid JSON: {exc}") from exc


def _resolve_workspace_name(workspace_ref: str) -> str:
    pctx = init_platform(need_executor=False)
    workspace_name, _ = ensure_workspace_registered(workspace_ref, pctx.workspace_manager)
    return workspace_name


def _validate_payload(
    *,
    name: str,
    channel_type: str,
    json_payload: str,
    enabled: bool | None,
) -> dict[str, Any]:
    from intent_claw.channels.config import parse_channel_config

    payload = _parse_json_object(json_payload)
    payload["name"] = name
    payload["type"] = channel_type
    if enabled is not None:
        payload["enabled"] = enabled
    else:
        payload["enabled"] = bool(payload.get("enabled", True))
    config = parse_channel_config(payload)
    return config.model_dump()


def _show_json(data: dict[str, Any]) -> None:
    console.print(Syntax(json.dumps(data, indent=2, ensure_ascii=False), "json", line_numbers=True))


def _print_channel_rows(rows: list[dict[str, Any]], *, scope: str) -> None:
    if not rows:
        console.print("[dim]No channels found.[/dim]")
        return

    table = Table(title=f"{scope} Channels", show_header=True)
    table.add_column("Name", style="cyan")
    table.add_column("Type")
    table.add_column("Enabled")
    table.add_column("Running")

    for row in rows:
        table.add_row(
            str(row.get("name", "")),
            str(row.get("type", "")),
            "yes" if bool(row.get("enabled", True)) else "no",
            "yes" if bool(row.get("running", False)) else "no",
        )
    console.print(table)


def _local_global_channels() -> list[dict[str, Any]]:
    from intent_claw.ingress.store import ChannelStore
    from intent_claw.store import init_global_db

    init_global_db()
    store = ChannelStore()
    rows: list[dict[str, Any]] = []
    for record in store.list_channels():
        payload = _json_object(json.loads(record.metadata_json))
        rows.append({
            "name": record.name,
            "type": str(payload.get("type", "")),
            "enabled": bool(payload.get("enabled", True)),
            "running": False,
            "config": payload,
        })
    return rows


def _save_global_channel(name: str, payload: dict[str, Any]) -> None:
    from intent_claw.ingress.store import ChannelStore
    from intent_claw.store import init_global_db

    init_global_db()
    ChannelStore().save_channel(name, payload)


def _delete_global_channel(name: str) -> bool:
    from intent_claw.ingress.store import ChannelStore
    from intent_claw.store import init_global_db

    init_global_db()
    return ChannelStore().delete_channel(name)


def _get_global_channel(name: str) -> dict[str, Any] | None:
    from intent_claw.ingress.store import ChannelStore
    from intent_claw.store import init_global_db

    init_global_db()
    return ChannelStore().get_channel(name)


def _local_workspace_channels(workspace: str) -> list[dict[str, Any]]:
    pctx = init_platform(need_executor=False)
    mgr = pctx.workspace_manager
    rows: list[dict[str, Any]] = []
    for payload in mgr.list_workspace_channel_configs(workspace):
        logical_name = mgr._workspace_channel_logical_name(payload)
        rows.append({
            "name": logical_name,
            "type": str(payload.get("type", "")),
            "enabled": bool(payload.get("enabled", True)),
            "running": mgr.is_workspace_channel_running(workspace, logical_name),
            "config": payload,
        })
    return rows


def _save_workspace_channel(workspace: str, name: str, payload: dict[str, Any]) -> None:
    pctx = init_platform(need_executor=False)
    pctx.workspace_manager.put_workspace_channel_config(workspace, name, payload)


def _delete_workspace_channel(workspace: str, name: str) -> bool:
    pctx = init_platform(need_executor=False)
    return pctx.workspace_manager.delete_workspace_channel_config(workspace, name)


def _get_workspace_channel(workspace: str, name: str) -> dict[str, Any] | None:
    pctx = init_platform(need_executor=False)
    return pctx.workspace_manager.get_workspace_channel_config(workspace, name)


def _global_live_put(base_url: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = httpx.put(f"{base_url}/channels/{name}", json=payload, timeout=5.0)
    response.raise_for_status()
    return response.json()


def _global_live_delete(base_url: str, name: str) -> dict[str, Any]:
    response = httpx.delete(f"{base_url}/channels/{name}", timeout=5.0)
    response.raise_for_status()
    return response.json()


def _global_live_restart(base_url: str, name: str) -> dict[str, Any]:
    response = httpx.post(f"{base_url}/channels/{name}/restart", timeout=5.0)
    response.raise_for_status()
    return response.json()


def _workspace_live_put(base_url: str, workspace: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = httpx.put(
        f"{base_url}/workspaces/{workspace}/channels/{name}",
        json=payload,
        timeout=5.0,
    )
    response.raise_for_status()
    return response.json()


def _workspace_live_delete(base_url: str, workspace: str, name: str) -> dict[str, Any]:
    response = httpx.delete(f"{base_url}/workspaces/{workspace}/channels/{name}", timeout=5.0)
    response.raise_for_status()
    return response.json()


def _workspace_live_restart(base_url: str, workspace: str, name: str) -> dict[str, Any]:
    response = httpx.post(
        f"{base_url}/workspaces/{workspace}/channels/{name}/restart",
        timeout=5.0,
    )
    response.raise_for_status()
    return response.json()


def _save_then_live(
    *,
    save_fn,
    live_fn,
    strict_live: bool,
    saved_message: str,
    gateway_url: str | None,
) -> None:
    save_fn()
    base_url = _maybe_online_gateway(gateway_url, strict_if_explicit=strict_live)
    if base_url is None:
        console.print(f"[yellow]{saved_message}. Gateway offline; live apply skipped.[/yellow]")
        return
    try:
        result = live_fn(base_url)
    except Exception as exc:
        console.print(f"[red]{saved_message}, but live apply failed: {exc}[/red]")
        raise typer.Exit(1)
    payload = _json_object(result)
    if payload.get("started") is True or payload.get("restarted") is True or payload.get("deleted") is True:
        console.print(f"[green]{saved_message} and applied live.[/green]")
    elif payload.get("started") is False:
        console.print(f"[yellow]{saved_message}. Gateway accepted the config but did not start it.[/yellow]")
    else:
        console.print(f"[green]{saved_message} and synced live.[/green]")
    _show_json(payload)


@channel_app.command("types")
def channel_types() -> None:
    """List the registered channel types."""
    from intent_claw.channels.config import list_channel_types

    table = Table(title="Channel Types", show_header=True)
    table.add_column("Type", style="cyan")
    for channel_type in list_channel_types():
        table.add_row(channel_type)
    console.print(table)


@channel_app.command("schema")
def channel_schema(
    channel_type: str = typer.Argument(..., help="Channel type"),
) -> None:
    """Show the JSON schema for a channel type."""
    from intent_claw.channels.config import get_channel_config_class

    schema = get_channel_config_class(channel_type).model_json_schema()
    _show_json(schema)


@channel_app.command("list")
def channel_list(
    live: bool = typer.Option(False, "--live", help="Read from a running gateway"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """List global channels."""
    if live:
        base_url = _require_online_gateway(gateway_url)
        response = httpx.get(f"{base_url}/channels", timeout=5.0)
        response.raise_for_status()
        _print_channel_rows(response.json().get("channels", []), scope="Global")
        return
    _print_channel_rows(_local_global_channels(), scope="Global")


@channel_app.command("show")
def channel_show(
    name: str = typer.Argument(..., help="Channel name"),
    live: bool = typer.Option(False, "--live", help="Read from a running gateway"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Show a global channel config."""
    if live:
        base_url = _require_online_gateway(gateway_url)
        response = httpx.get(f"{base_url}/channels/{name}", timeout=5.0)
        if response.status_code == 404:
            console.print(f"[red]Channel '{name}' not found.[/red]")
            raise typer.Exit(1)
        response.raise_for_status()
        _show_json(_json_object(response.json()))
        return

    payload = _get_global_channel(name)
    if payload is None:
        console.print(f"[red]Channel '{name}' not found.[/red]")
        raise typer.Exit(1)
    _show_json(payload)


@channel_app.command("add")
def channel_add(
    name: str = typer.Argument(..., help="Channel name"),
    channel_type: str = typer.Option(..., "--type", help="Channel type"),
    json_payload: str = typer.Option(..., "--json", help="Channel config JSON"),
    enabled: bool | None = typer.Option(None, "--enabled/--disabled", help="Override enabled state"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Add a global channel."""
    if _get_global_channel(name) is not None:
        console.print(f"[red]Channel '{name}' already exists.[/red]")
        raise typer.Exit(1)
    payload = _validate_payload(name=name, channel_type=channel_type, json_payload=json_payload, enabled=enabled)
    _save_then_live(
        save_fn=lambda: _save_global_channel(name, payload),
        live_fn=lambda base_url: _global_live_put(base_url, name, payload),
        strict_live=True,
        saved_message=f"Saved global channel '{name}'",
        gateway_url=gateway_url,
    )


@channel_app.command("update")
def channel_update(
    name: str = typer.Argument(..., help="Channel name"),
    channel_type: str = typer.Option(..., "--type", help="Channel type"),
    json_payload: str = typer.Option(..., "--json", help="Channel config JSON"),
    enabled: bool | None = typer.Option(None, "--enabled/--disabled", help="Override enabled state"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Update a global channel."""
    if _get_global_channel(name) is None:
        console.print(f"[red]Channel '{name}' not found.[/red]")
        raise typer.Exit(1)
    payload = _validate_payload(name=name, channel_type=channel_type, json_payload=json_payload, enabled=enabled)
    _save_then_live(
        save_fn=lambda: _save_global_channel(name, payload),
        live_fn=lambda base_url: _global_live_put(base_url, name, payload),
        strict_live=True,
        saved_message=f"Updated global channel '{name}'",
        gateway_url=gateway_url,
    )


@channel_app.command("remove")
def channel_remove(
    name: str = typer.Argument(..., help="Channel name"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Remove a global channel."""
    if not _delete_global_channel(name):
        console.print(f"[red]Channel '{name}' not found.[/red]")
        raise typer.Exit(1)
    base_url = _maybe_online_gateway(gateway_url, strict_if_explicit=True)
    if base_url is None:
        console.print(f"[yellow]Removed global channel '{name}'. Gateway offline; live removal skipped.[/yellow]")
        return
    try:
        result = _global_live_delete(base_url, name)
    except Exception as exc:
        console.print(f"[red]Removed global channel '{name}', but live removal failed: {exc}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]Removed global channel '{name}' and applied live.[/green]")
    _show_json(_json_object(result))


@channel_app.command("restart")
def channel_restart(
    name: str = typer.Argument(..., help="Channel name"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Restart a global channel on a running gateway."""
    base_url = _require_online_gateway(gateway_url)
    try:
        result = _global_live_restart(base_url, name)
    except Exception as exc:
        console.print(f"[red]Failed to restart channel '{name}': {exc}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]Restarted global channel '{name}'.[/green]")
    _show_json(_json_object(result))


@workspace_channel_app.command("list")
def workspace_channel_list(
    workspace: str = typer.Argument(..., help="Workspace name or path"),
    live: bool = typer.Option(False, "--live", help="Read from a running gateway"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """List workspace-scoped channels."""
    workspace_name = _resolve_workspace_name(workspace)
    if live:
        base_url = _require_online_gateway(gateway_url)
        response = httpx.get(f"{base_url}/workspaces/{workspace_name}/channels", timeout=5.0)
        response.raise_for_status()
        _print_channel_rows(response.json().get("channels", []), scope=f"Workspace:{workspace_name}")
        return
    _print_channel_rows(_local_workspace_channels(workspace_name), scope=f"Workspace:{workspace_name}")


@workspace_channel_app.command("show")
def workspace_channel_show(
    workspace: str = typer.Argument(..., help="Workspace name or path"),
    name: str = typer.Argument(..., help="Channel name"),
    live: bool = typer.Option(False, "--live", help="Read from a running gateway"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Show a workspace-scoped channel config."""
    workspace_name = _resolve_workspace_name(workspace)
    if live:
        base_url = _require_online_gateway(gateway_url)
        response = httpx.get(
            f"{base_url}/workspaces/{workspace_name}/channels/{name}",
            timeout=5.0,
        )
        if response.status_code == 404:
            console.print(f"[red]Workspace channel '{name}' not found.[/red]")
            raise typer.Exit(1)
        response.raise_for_status()
        _show_json(_json_object(response.json()))
        return

    payload = _get_workspace_channel(workspace_name, name)
    if payload is None:
        console.print(f"[red]Workspace channel '{name}' not found.[/red]")
        raise typer.Exit(1)
    _show_json(payload)


@workspace_channel_app.command("add")
def workspace_channel_add(
    workspace: str = typer.Argument(..., help="Workspace name or path"),
    name: str = typer.Argument(..., help="Channel name"),
    channel_type: str = typer.Option(..., "--type", help="Channel type"),
    json_payload: str = typer.Option(..., "--json", help="Channel config JSON"),
    enabled: bool | None = typer.Option(None, "--enabled/--disabled", help="Override enabled state"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Add a workspace-scoped channel."""
    workspace_name = _resolve_workspace_name(workspace)
    if _get_workspace_channel(workspace_name, name) is not None:
        console.print(f"[red]Workspace channel '{name}' already exists.[/red]")
        raise typer.Exit(1)
    payload = _validate_payload(name=name, channel_type=channel_type, json_payload=json_payload, enabled=enabled)
    _save_then_live(
        save_fn=lambda: _save_workspace_channel(workspace_name, name, payload),
        live_fn=lambda base_url: _workspace_live_put(base_url, workspace_name, name, payload),
        strict_live=True,
        saved_message=f"Saved workspace channel '{name}' in '{workspace_name}'",
        gateway_url=gateway_url,
    )


@workspace_channel_app.command("update")
def workspace_channel_update(
    workspace: str = typer.Argument(..., help="Workspace name or path"),
    name: str = typer.Argument(..., help="Channel name"),
    channel_type: str = typer.Option(..., "--type", help="Channel type"),
    json_payload: str = typer.Option(..., "--json", help="Channel config JSON"),
    enabled: bool | None = typer.Option(None, "--enabled/--disabled", help="Override enabled state"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Update a workspace-scoped channel."""
    workspace_name = _resolve_workspace_name(workspace)
    if _get_workspace_channel(workspace_name, name) is None:
        console.print(f"[red]Workspace channel '{name}' not found.[/red]")
        raise typer.Exit(1)
    payload = _validate_payload(name=name, channel_type=channel_type, json_payload=json_payload, enabled=enabled)
    _save_then_live(
        save_fn=lambda: _save_workspace_channel(workspace_name, name, payload),
        live_fn=lambda base_url: _workspace_live_put(base_url, workspace_name, name, payload),
        strict_live=True,
        saved_message=f"Updated workspace channel '{name}' in '{workspace_name}'",
        gateway_url=gateway_url,
    )


@workspace_channel_app.command("remove")
def workspace_channel_remove(
    workspace: str = typer.Argument(..., help="Workspace name or path"),
    name: str = typer.Argument(..., help="Channel name"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Remove a workspace-scoped channel."""
    workspace_name = _resolve_workspace_name(workspace)
    if not _delete_workspace_channel(workspace_name, name):
        console.print(f"[red]Workspace channel '{name}' not found.[/red]")
        raise typer.Exit(1)
    base_url = _maybe_online_gateway(gateway_url, strict_if_explicit=True)
    if base_url is None:
        console.print(
            f"[yellow]Removed workspace channel '{name}' from '{workspace_name}'. Gateway offline; live removal skipped.[/yellow]"
        )
        return
    try:
        result = _workspace_live_delete(base_url, workspace_name, name)
    except Exception as exc:
        console.print(
            f"[red]Removed workspace channel '{name}' from '{workspace_name}', but live removal failed: {exc}[/red]"
        )
        raise typer.Exit(1)
    console.print(f"[green]Removed workspace channel '{name}' from '{workspace_name}' and applied live.[/green]")
    _show_json(_json_object(result))


@workspace_channel_app.command("restart")
def workspace_channel_restart(
    workspace: str = typer.Argument(..., help="Workspace name or path"),
    name: str = typer.Argument(..., help="Channel name"),
    gateway_url: str | None = typer.Option(None, "--gateway-url", help="Gateway base URL"),
) -> None:
    """Restart a workspace-scoped channel on a running gateway."""
    workspace_name = _resolve_workspace_name(workspace)
    base_url = _require_online_gateway(gateway_url)
    try:
        result = _workspace_live_restart(base_url, workspace_name, name)
    except Exception as exc:
        console.print(f"[red]Failed to restart workspace channel '{name}': {exc}[/red]")
        raise typer.Exit(1)
    console.print(f"[green]Restarted workspace channel '{name}' in '{workspace_name}'.[/green]")
    _show_json(_json_object(result))
