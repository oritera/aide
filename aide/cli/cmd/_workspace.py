"""Workspace detection and resolution helpers."""

from pathlib import Path
from intent_config.paths import AIDE_WORKSPACE_DIRNAME


def get_default_workspace() -> str:
    """Return the workspace default from aide.yaml, for typer Option defaults."""
    from intent_config import ConfigManager
    return ConfigManager().config.claw.workspace


def find_workspace_root(start: Path | None = None) -> Path | None:
    """Walk up from *start* (default: cwd) looking for ``.aide/`` directory.

    Similar to how git finds ``.git/`` — works from any subdirectory.
    Returns the **project root** (parent of ``.aide/``), or ``None``.
    """
    current = (start or Path.cwd()).resolve()
    for _ in range(50):  # safety limit
        if (current / AIDE_WORKSPACE_DIRNAME).is_dir():
            return current
        parent = current.parent
        if parent == current:  # filesystem root
            break
        current = parent
    return None


def resolve_workspace_path(workspace: str) -> Path:
    """Resolve a ``-w`` argument to a project root Path.

    Accepts a registered workspace **name** (DB lookup) or a filesystem
    **path**.  Auto-detects from CWD when *workspace* is empty.
    """
    ws = auto_detect_workspace(workspace)

    # Try DB lookup first — allows `-w my-ws` by name
    try:
        from intent_claw.store import init_global_db
        from intent_claw.workspace.store import WorkspaceStore

        init_global_db()
        rec = WorkspaceStore().get(ws)
        if rec and rec.project_root:
            return Path(rec.project_root).expanduser().resolve()
    except Exception:
        pass

    return Path(ws).expanduser().resolve()


def resolve_workspace_data_root(workspace: str) -> Path:
    """Resolve a workspace argument to its canonical ``.aide`` data root."""
    root = resolve_workspace_path(workspace)
    if root.name == AIDE_WORKSPACE_DIRNAME:
        return root
    return root / AIDE_WORKSPACE_DIRNAME


def auto_detect_workspace(workspace: str) -> str:
    """Resolve workspace with git-like auto-detection.

    Priority:
    1. Explicit ``-w`` value (non-empty, differs from global default) — use it
    2. Walk up from CWD to find ``.aide/`` (git-like discovery)
    3. Fall back to config default
    """
    default = get_default_workspace()

    # Explicit user value takes precedence
    if workspace and workspace != default:
        return workspace

    # Git-like: walk up from CWD to find .aide/
    root = find_workspace_root()
    if root is not None:
        return str(root)

    # Fall back to config
    return default
