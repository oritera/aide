"""Shared path constants for the intent_claw package."""

from __future__ import annotations

from pathlib import Path
from intent_config.paths import (
    AIDE_CONFIG_FILENAME,
    AIDE_CONTAINER_CONFIG_PATH,
    AIDE_DEFAULT_DATA_ROOT,
    AIDE_DEFAULT_WORKSPACE_ROOT,
    AIDE_HOME_DIR,
    AIDE_WORKSPACE_DIRNAME,
)

# Default resource directory — ships with the project as templates.
# Path: aide/resources/ (two levels up from src/intent_claw/paths.py)
RESOURCES_DIR = Path(__file__).resolve().parents[2] / "resources"

RESOURCE_DIR_NAMES = (
    "skills",
    "patterns",
    "connectors",
    "tools",
    "prompts",
    "tasks",
    "memories",
    "templates",
)


def resource_dir(name: str) -> Path:
    """Return the top-level resource directory for a resource category."""

    return RESOURCES_DIR / name


def builtin_resource_dir(name: str) -> Path:
    """Return the builtin default resource directory for a category."""

    return resource_dir(name)


def default_codex_infra_paths() -> list[Path]:
    """Discover builtin infra manifests for codex-managed tool execution."""
    tools_dir = builtin_resource_dir("tools")
    builtin = tools_dir / "infra.yaml"
    return [builtin] if builtin.exists() else []


__all__ = [
    "AIDE_CONFIG_FILENAME",
    "AIDE_CONTAINER_CONFIG_PATH",
    "AIDE_DEFAULT_DATA_ROOT",
    "AIDE_DEFAULT_WORKSPACE_ROOT",
    "AIDE_HOME_DIR",
    "AIDE_WORKSPACE_DIRNAME",
    "RESOURCES_DIR",
    "RESOURCE_DIR_NAMES",
    "resource_dir",
    "builtin_resource_dir",
    "default_codex_infra_paths",
]
