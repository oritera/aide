"""Workspace resource sync — copy global resources into workspace config roots."""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from intent_claw.models.workspace import ResourceType

log = logging.getLogger(__name__)

# ── Transition state files from earlier resource tracking ──────────

_STATE_FILE = ".managed-resources.json"
_SYNCED_FILE = ".synced-paths.json"
_SELECTION_FILE = ".resource-selection.json"


def cleanup_transition_files(config_root: Path) -> None:
    """Remove superseded resource-tracking files after resources_json takes over."""
    for name in (_STATE_FILE, _SELECTION_FILE):
        path = config_root / name
        if path.exists():
            try:
                path.unlink()
                log.info("Removed superseded state file: %s", path)
            except OSError:
                log.debug("Failed to remove superseded state file: %s", path, exc_info=True)


def load_synced_paths(config_root: Path) -> set[str]:
    """Load previously synced paths from tracking file."""
    path = config_root / _SYNCED_FILE
    if not path.exists():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return {str(p) for p in data}
    except Exception:
        log.debug("Failed to read synced paths: %s", path)
    return set()


def save_synced_paths(config_root: Path, paths: set[str]) -> None:
    """Save synced paths to tracking file."""
    path = config_root / _SYNCED_FILE
    path.write_text(json.dumps(sorted(paths)), encoding="utf-8")


# ── Resource locator registry ──────────────────────────────────────


@dataclass(frozen=True)
class LocatorSpec:
    """Describes how to find a resource of a given type in the global root."""

    resource_type: ResourceType
    subdir: str  # e.g. "skills", "patterns"
    kind: "LocatorKind"
    extensions: tuple[str, ...] = ()


class LocatorKind(StrEnum):
    DIR = "dir"
    FILE = "file"


SYNCABLE_RESOURCE_LOCATORS = (
    LocatorSpec(ResourceType.SKILL, subdir="skills", kind=LocatorKind.DIR),
    LocatorSpec(ResourceType.PATTERN, subdir="patterns", kind=LocatorKind.FILE, extensions=(".yaml", ".yml")),
    LocatorSpec(ResourceType.CONNECTOR, subdir="connectors", kind=LocatorKind.FILE, extensions=(".py",)),
    LocatorSpec(ResourceType.TASK, subdir="tasks", kind=LocatorKind.DIR),
    LocatorSpec(ResourceType.PROMPT, subdir="prompts", kind=LocatorKind.FILE, extensions=(".md",)),
)


def _locate_resource(
    root: Path, spec: LocatorSpec, name: str,
) -> tuple[Path, Path, LocatorKind] | None:
    """Locate a resource in the global root. Returns (src, relative_path, kind) or None."""
    if spec.kind is LocatorKind.DIR:
        src = root / spec.subdir / name
        return (src, Path(spec.subdir) / name, spec.kind) if src.exists() else None
    # File resource: try each extension
    for ext in spec.extensions:
        src = root / spec.subdir / f"{name}{ext}"
        if src.exists():
            return src, Path(spec.subdir) / f"{name}{ext}", spec.kind
    return None


# ── Core copy primitive ────────────────────────────────────────────


def copy_path(src: Path, dst: Path, *, kind: LocatorKind) -> None:
    """Copy a file or directory from src to dst."""
    if kind is LocatorKind.DIR:
        shutil.copytree(src, dst, dirs_exist_ok=True, copy_function=shutil.copyfile)
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copy2(src, dst)
    except (PermissionError, OSError):
        shutil.copyfile(src, dst)


# ── Stale file cleanup ────────────────────────────────────────────


def _remove_path(target: Path) -> None:
    """Remove a file or directory."""
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    elif target.exists():
        target.unlink()


# ── Generic sync ───────────────────────────────────────────────────


def sync_resources(
    config_root: Path,
    desired: dict[str, list[str]],
    *,
    root: Path,
    builtin_root: Path | None = None,
) -> set[str]:
    """Sync all resource types from global root to workspace config root.

    Returns the set of relative paths that were synced (for stale cleanup).
    Memory resources are intentionally not copied into the workspace layout:
    workspace runtime memory lives in memory.md, while global memory resources
    remain catalog/template bindings.
    When builtin_root is provided, resources not found in root are looked up there.
    """
    synced_paths: set[str] = set()

    # Standard resource types via locator registry
    for spec in SYNCABLE_RESOURCE_LOCATORS:
        names = desired.get(spec.resource_type.field_name, [])
        for name in names:
            resolved = _locate_resource(root, spec, name)
            if resolved is None and builtin_root is not None:
                resolved = _locate_resource(builtin_root, spec, name)
            if resolved is None:
                log.debug("Skipping missing %s '%s'", spec.resource_type.value, name)
                continue
            src, relative, kind = resolved
            copy_path(src, config_root / relative, kind=kind)
            synced_paths.add(relative.as_posix())

    return synced_paths


def remove_stale_resources(
    config_root: Path,
    synced_paths: set[str],
    previous_paths: set[str],
) -> None:
    """Remove resources that were previously synced but are no longer desired."""
    stale = sorted(previous_paths - synced_paths, key=lambda r: (r.count("/"), r), reverse=True)
    for rel in stale:
        _remove_path(config_root / Path(rel))


def discover_managed_paths(config_root: Path, desired: dict[str, list[str]]) -> set[str]:
    """Compute paths that would exist on disk from a desired resource set.

    Only returns paths for resources listed in `desired` that actually exist on disk.
    This avoids accidentally deleting user-created local resources.
    """
    paths: set[str] = set()
    for spec in SYNCABLE_RESOURCE_LOCATORS:
        for name in desired.get(spec.resource_type.field_name, []):
            if spec.kind is LocatorKind.DIR:
                candidate = config_root / spec.subdir / name
                if candidate.exists():
                    paths.add((Path(spec.subdir) / name).as_posix())
            elif spec.kind is LocatorKind.FILE:
                for ext in spec.extensions:
                    candidate = config_root / spec.subdir / f"{name}{ext}"
                    if candidate.exists():
                        paths.add((Path(spec.subdir) / f"{name}{ext}").as_posix())
                        break
    return paths


# ── Previous on-disk tracking snapshot ──────────────────────────────


def load_previous_state(config_root: Path) -> dict[str, dict[str, str]]:
    """Load an earlier managed-resource snapshot. Returns empty dict if not found."""
    path = config_root / _STATE_FILE
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        log.warning("Failed to parse managed resource state: %s", path)
        return {}
    resources = payload.get("resources", {})
    if not isinstance(resources, dict):
        return {}
    return {
        str(p): {
            "kind": str(m.get("kind", "")),
            "resource_type": str(m.get("resource_type", "")),
            "name": str(m.get("name", "")),
            "source": str(m.get("source", "global")),
        }
        for p, m in resources.items()
        if isinstance(m, dict)
    }
