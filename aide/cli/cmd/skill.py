"""aide skill — Skill management subcommands.

- list    — list skills in workspace
- show    — show skill content + metadata
- create  — create a new skill scaffold
- delete  — delete a skill directory
- search  — search skill registries
- install — install a skill from registry
- update  — update installed skills
- run     — run a skill (pattern-based or SKILL.md)
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from rich.table import Table

skill_app = typer.Typer(name="skill", help="Skill management")

console = Console()


def _resolve_ws(workspace: str | None) -> Path:
    from aide.cli.cmd.utils import auto_detect_workspace, resolve_workspace_path
    ws = resolve_workspace_path(auto_detect_workspace(workspace or ""))
    ws.mkdir(parents=True, exist_ok=True)
    return ws


def _build_registry_manager():
    """Build a RegistryManager using aide config as the durable source."""
    from intent_claw.registry.manager import RegistryManager

    return RegistryManager.from_config(include_default_clawhub=True)


def _require_registry_manager():
    mgr = _build_registry_manager()
    if mgr is None:
        console.print("[red]No skill registry configured.[/red]")
        raise typer.Exit(1)
    return mgr


def _resolve_skill_root(workspace: str | None, *, global_skill: bool) -> Path:
    if not global_skill:
        return _resolve_ws(workspace)
    from intent_config import ConfigManager

    data_root = Path(ConfigManager().config.claw.data_root).expanduser()
    root = data_root / "resources"
    root.mkdir(parents=True, exist_ok=True)
    return root


@skill_app.command("list")
def skill_list(
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
) -> None:
    """List all skills in the workspace."""
    from intent_claw.skills.loader import SkillsLoader

    ws = _resolve_ws(workspace)
    loader = SkillsLoader(ws)
    loader.discover()

    if not loader.skills:
        console.print("[dim]No skills found.[/dim]")
        return

    table = Table(title="Skills", show_header=True)
    table.add_column("Name", style="cyan")
    table.add_column("Description")
    table.add_column("Always", style="yellow")
    table.add_column("Path", style="dim")

    for s in loader.skills.values():
        table.add_row(s.name, s.description, str(s.always), str(s.path.parent))

    console.print(table)


@skill_app.command("show")
def skill_show(
    name: str = typer.Argument(..., help="Skill name"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
) -> None:
    """Show skill content and metadata."""
    from intent_claw.skills.loader import SkillsLoader

    ws = _resolve_ws(workspace)
    loader = SkillsLoader(ws)
    loader.discover()

    skill = loader.skills.get(name)
    if skill is None:
        console.print(f"[red]Skill '{name}' not found.[/red]")
        raise typer.Exit(1)

    console.print(f"[bold cyan]Skill: {skill.name}[/bold cyan]")
    console.print(f"  Description: {skill.description}")
    console.print(f"  Always: {skill.always}")
    console.print(f"  Path: {skill.path}")
    if skill.requirements:
        console.print(f"  Requirements: {', '.join(skill.requirements)}")
    console.print()
    console.print(skill.content)


@skill_app.command("create")
def skill_create(
    name: str = typer.Argument(..., help="Skill name"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    global_skill: bool = typer.Option(
        False, "--global", "-g", help="Create as global skill (~/.aide/resources/)"
    ),
    description: str = typer.Option("", "--description", "-d", help="Skill description"),
) -> None:
    """Create a new skill scaffold.

    Use -g/--global to create a global skill available to all workspaces
    (~/.aide/resources/skills/), otherwise create in workspace.
    """
    ws = _resolve_skill_root(workspace, global_skill=global_skill)
    skill_dir = ws / "skills" / name
    if skill_dir.exists():
        console.print(f"[red]Skill '{name}' already exists at {skill_dir}[/red]")
        raise typer.Exit(1)

    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_file = skill_dir / "SKILL.md"
    content = (
        f"---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        f"always: false\n"
        f"---\n\n"
        f"# {name}\n\n"
        f"Describe your skill instructions here.\n"
    )
    skill_file.write_text(content, encoding="utf-8")
    console.print(f"[green]Created skill '{name}' at {skill_dir}[/green]")


@skill_app.command("delete")
def skill_delete(
    name: str = typer.Argument(..., help="Skill name"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    global_skill: bool = typer.Option(
        False, "--global", "-g", help="Delete from global skills (~/.aide/resources/)"
    ),
    force: bool = typer.Option(False, "--force", "-f", help="Skip confirmation"),
) -> None:
    """Delete a skill directory.

    Use -g/--global to delete a global skill, otherwise delete from workspace.
    """
    ws = _resolve_skill_root(workspace, global_skill=global_skill)
    skill_dir = ws / "skills" / name
    if not skill_dir.exists():
        console.print(f"[red]Skill '{name}' not found at {skill_dir}[/red]")
        raise typer.Exit(1)

    if not force:
        confirm = typer.confirm(f"Delete skill '{name}' at {skill_dir}?")
        if not confirm:
            console.print("[dim]Cancelled.[/dim]")
            return

    shutil.rmtree(skill_dir)
    console.print(f"[green]Deleted skill '{name}'[/green]")


@skill_app.command("search")
def skill_search(
    query: str = typer.Argument(..., help="Search query"),
) -> None:
    """Search skill registries (default: clawhub.ai)."""
    mgr = _require_registry_manager()

    async def _search() -> None:
        results = await mgr.search(query)
        if not results:
            console.print("[dim]No results found.[/dim]")
            return

        table = Table(title=f"Search: {query}", show_header=True)
        table.add_column("Name", style="cyan")
        table.add_column("Description")
        table.add_column("Version", style="yellow")
        table.add_column("Score", style="dim")

        for r in results:
            table.add_row(r.slug, r.description, r.version, f"{r.score:.2f}")

        console.print(table)

    asyncio.run(_search())


@skill_app.command("install")
def skill_install(
    slug: str = typer.Argument(..., help="Skill slug to install"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    global_skill: bool = typer.Option(
        False, "--global", "-g", help="Install globally to ~/.aide/resources/"
    ),
) -> None:
    """Install a skill from registry (default: clawhub.ai).

    Use -g/--global to install globally (available to all workspaces),
    otherwise install to the specified workspace.
    """
    mgr = _require_registry_manager()
    ws = _resolve_skill_root(workspace, global_skill=global_skill)

    async def _install() -> str:
        return await mgr.install(slug, ws)

    msg = asyncio.run(_install())
    console.print(msg)


@skill_app.command("update")
def skill_update(
    slug: Optional[str] = typer.Argument(None, help="Skill slug to update (omit for --all)"),
    workspace: str = typer.Option(
        None, "--workspace", "-w", help="Workspace directory"
    ),
    global_skill: bool = typer.Option(
        False, "--global", "-g", help="Update global skills in ~/.aide/resources/"
    ),
    all_skills: bool = typer.Option(False, "--all", "-a", help="Update all installed skills"),
) -> None:
    """Update installed skills from registry.

    Use -g/--global to update global skills, otherwise update in workspace.
    """
    if not slug and not all_skills:
        console.print("[red]Specify a skill slug or use --all.[/red]")
        raise typer.Exit(1)

    mgr = _require_registry_manager()
    ws = _resolve_skill_root(workspace, global_skill=global_skill)

    async def _update() -> None:
        if all_skills:
            results = await mgr.update_all(ws)
            for msg in results:
                console.print(msg)
        else:
            msg = await mgr.update(slug, ws)  # type: ignore[arg-type]
            console.print(msg)

    asyncio.run(_update())

