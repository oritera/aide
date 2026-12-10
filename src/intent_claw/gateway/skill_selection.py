"""Skill selection helpers for gateway task interactions."""

from __future__ import annotations

from intent_claw.skills.loader import SkillsLoader
from intent_claw.workspace.manager import WorkspaceManager


def resolve_workspace_skill_names(
    mgr: WorkspaceManager,
    workspace: str,
    names: list[str],
) -> list[str]:
    """Resolve requested names against the workspace-visible skill catalog."""
    requested = list(dict.fromkeys(name.strip() for name in names if name.strip()))
    if not requested:
        return []

    loader = SkillsLoader(mgr.resolve_config_root(workspace))
    loader.discover()
    available = set(loader.skills)
    missing = [name for name in requested if name not in available]
    if missing:
        raise ValueError(f"Unknown workspace skill: {', '.join(missing)}")
    return requested
