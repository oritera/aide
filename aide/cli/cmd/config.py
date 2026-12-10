"""
Config 命令 - 配置管理

管理 APG 配置文件，包括：
- 显示当前配置
- 初始化配置文件
- 设置配置值
- 配置验证
"""

from __future__ import annotations

from pathlib import Path

import typer
import yaml
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from intent_config.paths import AIDE_CONFIG_FILENAME, AIDE_HOME_DIR
from intent_core import config_manager

from .utils import mask_api_key


console = Console()


def config_command(
    show: bool = False,
    init: bool = False,
    path: Path | None = None,
    set_: str | None = None,
):
    """
    配置管理

    Args:
        show: 显示当前配置
        init: 初始化配置文件
        path: 配置文件路径
        set_: 设置配置值 (key=value, 用点号分隔路径)
    """
    if set_ is not None:
        _set_config(set_)
    elif init:
        _init_config(path)
    elif show:
        _show_config()
    else:
        console.print("[yellow]请使用 --show, --init 或 --set 选项[/yellow]")
        console.print("运行 'aide config --help' 查看帮助")


def _init_config(path: Path | None) -> None:
    """Interactive config initialization with executor auto-discovery."""
    output_path = path or Path.cwd() / AIDE_CONFIG_FILENAME

    if output_path.exists():
        if not typer.confirm(f"Config file exists: {output_path}. Overwrite?"):
            console.print("[yellow]Cancelled[/yellow]")
            raise typer.Exit(0)

    config_data = _interactive_config_wizard()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        yaml.dump(config_data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

    console.print(f"\n[green]Config written to {output_path}[/green]")
    executors = list(config_data.get("executors", {}).keys())
    if executors:
        console.print(f"  Executors: {', '.join(executors)}")


def _interactive_config_wizard() -> dict:
    """Run the interactive setup wizard. Returns a config dict ready for YAML."""
    from intent_core.executor.discovery import DiscoveryResult, discover_cli_executors

    console.print()

    # -- Step 1: Discover CLI executors + auth --
    console.print("[bold]Discovering CLI executors...[/bold]")
    discovered = discover_cli_executors()

    # Only offer auth-ready executors as default candidates
    ready: list[DiscoveryResult] = []
    for r in discovered:
        if r.auth_ok:
            console.print(f"  [green]✓[/green] {r.name}  [dim]({r.default_model})[/dim]  [green]auth ok[/green]")
            ready.append(r)
        else:
            console.print(f"  [yellow]![/yellow] {r.name}  [dim]({r.default_model})[/dim]  [yellow]{r.auth_status}[/yellow]")

    if not discovered:
        console.print("  [dim]No CLI executors found (codex, claude, opencode)[/dim]")

    # -- Step 2: Choose default provider --
    choices: list[str] = [r.name for r in ready]
    choices.append("manual")

    default_choice = choices[0] if ready else "manual"
    choice_display = ", ".join(choices)

    console.print(f"\n[bold]Default Provider[/bold]  [dim]({choice_display})[/dim]")
    chosen = typer.prompt("  Use as default", default=default_choice).strip().lower()

    config: dict = {"providers": {}, "claw": {"data_root": "~/.aide"}}

    chosen_result = next((r for r in ready if r.name == chosen), None)

    if chosen_result is not None:
        prov: dict = {
            "provider": chosen_result.provider_type,
            "model": chosen_result.default_model,
        }
        if chosen_result.api_key:
            prov["api_key"] = chosen_result.api_key
        config["providers"]["default"] = prov
        console.print(
            f"  [green]→[/green] default = {chosen_result.name} "
            f"[dim]({chosen_result.default_model})[/dim]"
        )
    else:
        # Manual provider setup
        provider = typer.prompt("  Provider", default="openai")
        model = typer.prompt("  Model", default="gpt-5.1-all")
        api_key = typer.prompt("  API Key", default="")
        base_url = typer.prompt("  Base URL (Enter to skip)", default="")

        config["providers"]["default"] = {"provider": provider, "model": model}
        if api_key:
            config["providers"]["default"]["api_key"] = api_key
        if base_url:
            config["providers"]["default"]["base_url"] = base_url

    # -- Step 3: Register remaining auth-ready executors --
    remaining = [r for r in ready if r is not chosen_result]
    if remaining:
        console.print()
        for r in remaining:
            if typer.confirm(f"  Also enable [bold]{r.name}[/bold] as a named executor?", default=True):
                provider_key = f"_auto_{r.name}"
                prov = {
                    "provider": r.provider_type,
                    "model": r.default_model,
                }
                if r.api_key:
                    prov["api_key"] = r.api_key
                config["providers"][provider_key] = prov
                config.setdefault("executors", {})[r.name] = {
                    "provider": provider_key,
                }

    return config


def _coerce_value(raw: str) -> bool | int | float | str:
    """Infer a typed value from a raw CLI string."""
    if raw.lower() in ("true", "yes"):
        return True
    if raw.lower() in ("false", "no"):
        return False
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    return raw


def _set_config(key_value: str) -> None:
    """Set a config value using dot-separated key path.

    Examples:
        providers.default.api_key=sk-xxx
        providers.default.model=claude-sonnet-4-20250514
        claw.workspace=./my-workspace
    """
    from intent_config import ConfigManager

    if "=" not in key_value:
        console.print("[red]Invalid format. Use: --set key=value[/red]")
        raise typer.Exit(1)

    key, value = key_value.split("=", 1)
    parts = key.strip().split(".")
    if not all(parts):
        console.print("[red]Invalid key path[/red]")
        raise typer.Exit(1)

    # Find or create config file
    cm = ConfigManager()
    config_path = cm.find_config_file()
    if config_path is None:
        config_path = AIDE_HOME_DIR / AIDE_CONFIG_FILENAME
        config_path.parent.mkdir(parents=True, exist_ok=True)
        data: dict = {}
    else:
        with open(config_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}

    # Set nested value by dot-separated path
    node = data
    for part in parts[:-1]:
        if part not in node or not isinstance(node[part], dict):
            node[part] = {}
        node = node[part]
    node[parts[-1]] = _coerce_value(value)

    # Write back
    with open(config_path, "w", encoding="utf-8") as f:
        yaml.dump(data, f, default_flow_style=False, allow_unicode=True)

    # Reset ConfigManager singleton so subsequent reads pick up the change
    ConfigManager._config = None

    console.print(f"[green]Set {key} = {value}[/green]")
    console.print(f"[dim]Config file: {config_path}[/dim]")


def _show_config() -> None:
    """显示当前配置"""
    config = config_manager.config

    console.print(
        Panel.fit("[bold cyan]当前配置[/bold cyan]", border_style="cyan")
    )

    # Provider 配置
    _show_provider_config(config)
    _show_executor_config(config)

    # Claw 配置
    _show_claw_config(config)

    # 配置文件路径
    config_path = config_manager.find_config_file()
    if config_path:
        console.print(f"\n[dim]配置文件: {config_path}[/dim]")
    else:
        console.print("\n[dim]使用内置默认配置[/dim]")


def _show_provider_config(config: any) -> None:
    """显示默认 Provider 配置"""
    provider_table = Table(
        title="Default Provider", show_header=True, header_style="bold magenta"
    )
    provider_table.add_column("Name", style="cyan")
    provider_table.add_column("类型", style="cyan")
    provider_table.add_column("API Key", style="yellow")
    provider_table.add_column("Base URL", style="green")
    provider_table.add_column("Model", style="blue")

    provider = config.providers["default"]
    provider_name = provider.provider.upper()
    full_model = f"{provider.provider}:{provider.model}"

    provider_table.add_row(
        "default",
        provider_name,
        mask_api_key(provider.api_key),
        provider.base_url or "默认",
        full_model,
    )

    console.print(provider_table)


def _show_executor_config(config: any) -> None:
    """显示命名 Executor 配置。"""
    executor_table = Table(
        title="Executors", show_header=True, header_style="bold magenta"
    )
    executor_table.add_column("Name", style="cyan")
    executor_table.add_column("Provider Ref", style="green")
    executor_table.add_column("Model Override", style="blue")
    executor_table.add_column("Reasoning", style="yellow")

    if not config.executors:
        executor_table.add_row("[dim](none)[/dim]", "", "", "")
    else:
        for name, executor in sorted(config.executors.items()):
            executor_table.add_row(
                name,
                executor.provider,
                executor.model or "[dim](inherit)[/dim]",
                executor.reasoning_effort or "[dim](inherit)[/dim]",
            )

    console.print(executor_table)


def _show_claw_config(config: any) -> None:
    """显示 Claw 配置"""
    claw = config.claw

    claw_table = Table(
        title="Claw 配置", show_header=True, header_style="bold magenta"
    )
    claw_table.add_column("Key", style="cyan")
    claw_table.add_column("Value", style="green")

    claw_table.add_row("workspace", claw.workspace)
    claw_table.add_row("memory_window", str(claw.memory_window))
    claw_table.add_row("max_history", str(claw.max_history))
    claw_table.add_row("memory.min_relevance", str(claw.memory.min_relevance))
    claw_table.add_row("memory.max_recall_entries", str(claw.memory.max_recall_entries))
    claw_table.add_row("sandbox.enabled", str(claw.sandbox.enabled))
    claw_table.add_row("gateway.host", claw.gateway.host)
    claw_table.add_row("gateway.port", str(claw.gateway.port))

    if claw.channels:
        names = ", ".join(ch.get("name", ch.get("type", "?")) for ch in claw.channels)
        claw_table.add_row("channels", names)
    else:
        claw_table.add_row("channels", "[dim](none)[/dim]")

    reg = claw.registry
    if reg.clawhub_url or reg.git_repo:
        parts = []
        if reg.clawhub_url:
            parts.append(f"hub={reg.clawhub_url}")
        if reg.git_repo:
            parts.append(f"git={reg.git_repo}")
        claw_table.add_row("registry", ", ".join(parts))
    else:
        claw_table.add_row("registry", "[dim](none)[/dim]")

    console.print(claw_table)
