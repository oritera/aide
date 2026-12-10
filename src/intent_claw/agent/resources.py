"""Prompt loading, search-path resolution, and template rendering for intent-claw.

Prompts are internal system assets bound to patterns and nodes — they are NOT
exposed to the AI agent. Domain-specific knowledge is injected via always=true
skills, not through this module.

All jinja2 rendering goes through :class:`~intent_core.prompt_loader.PromptLoader`.
This module provides the claw-specific factory :func:`create_prompt_loader` that
configures search directories (workspace override > managed > builtin).
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Iterable

from intent_claw.paths import RESOURCES_DIR
from intent_core.prompt_loader import PromptLoader

BUILTIN_PROMPT_DIR = RESOURCES_DIR / "prompts"

# Prompts that are seeded into workspace managed resources on creation.
# These are system prompts for patterns/nodes, NOT domain knowledge.
# Builtin prompts (marked ``builtin: true`` in frontmatter) are excluded.
_MANAGED_PROMPTS = sorted([
    "identity_claw",
    "hitl_ask_human",
    "project_context",
    "subagent_guidance",
    "workspace_identity",
])


def managed_prompt_names() -> list[str]:
    """Return prompt names that should be seeded into managed resources."""
    return list(_MANAGED_PROMPTS)


def prompt_search_dirs(
    *,
    config_root: Path | None = None,
    resource_root: Path | None = None,
) -> list[Path]:
    """Return prompt lookup directories in override order."""
    candidates: list[Path] = []
    if config_root is not None:
        candidates.append(config_root / "prompts")
    if resource_root is not None:
        candidates.append(resource_root / "prompts")
    else:
        candidates.append(RESOURCES_DIR / "prompts")
    candidates.append(BUILTIN_PROMPT_DIR)

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        unique.append(path)
    return unique


def create_prompt_loader(
    *,
    config_root: Path | None = None,
    resource_root: Path | None = None,
) -> PromptLoader:
    """Create a ``PromptLoader`` with workspace-aware search directories.

    This is the single entry point for obtaining a loader in the claw layer.
    """
    return PromptLoader(prompt_search_dirs(
        config_root=config_root,
        resource_root=resource_root,
    ))


def resolve_prompt_path(
    name: str,
    *,
    config_root: Path | None = None,
    resource_root: Path | None = None,
) -> Path | None:
    """Resolve a prompt asset path using the managed override precedence."""
    for prompt_dir in prompt_search_dirs(
        config_root=config_root,
        resource_root=resource_root,
    ):
        path = prompt_dir / f"{name}.md"
        if path.exists():
            return path
    return None


def load_intent_claw_prompt_asset(
    name: str,
    *,
    config_root: Path | None = None,
    resource_root: Path | None = None,
    cache: dict[str, str] | None = None,
) -> str:
    """Load a prompt asset with the managed override precedence.

    This compatibility helper keeps existing callers on a simple file-loading
    API while prompt templating goes through ``PromptLoader``.
    """
    cache_key = f"{name}|{config_root or ''}|{resource_root or ''}"
    if cache is not None and cache_key in cache:
        return cache[cache_key]

    path = resolve_prompt_path(
        name,
        config_root=config_root,
        resource_root=resource_root,
    )
    if path is None:
        return ""

    text = path.read_text(encoding="utf-8")
    if cache is not None:
        cache[cache_key] = text
    return text


def ensure_managed_prompt_assets(resource_root: Path) -> None:
    """Seed managed prompts into the mutable resource root when missing."""
    prompt_root = resource_root / "prompts"
    prompt_root.mkdir(parents=True, exist_ok=True)

    for name in _MANAGED_PROMPTS:
        src = BUILTIN_PROMPT_DIR / f"{name}.md"
        dst = prompt_root / f"{name}.md"
        if dst.exists() or not src.exists():
            continue
        shutil.copy2(src, dst)


def iter_managed_prompt_paths(
    *,
    config_root: Path | None = None,
    resource_root: Path | None = None,
) -> Iterable[Path]:
    """Iterate existing prompt directories in managed override order."""
    for prompt_dir in prompt_search_dirs(
        config_root=config_root,
        resource_root=resource_root,
    ):
        if not prompt_dir.exists():
            continue
        yield prompt_dir
