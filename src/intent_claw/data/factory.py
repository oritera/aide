"""Store factory — standardized instantiation for global and workspace stores.

Encodes the two-tier engine topology:
- Global stores: backed by ~/.aide/intent.db (shared across all workspaces)
- Workspace stores: backed by {workspace}/.aide/workspace.db (per-workspace)
"""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

from intent_claw.store import get_global_engine, get_workspace_engine, BaseStore

T = TypeVar("T", bound=BaseStore)


class StoreFactory:
    """Creates correctly-scoped store instances.

    Usage:
        task_store = StoreFactory.global_store(TaskStore)
        session_index = StoreFactory.workspace_store(SessionIndexStore, workspace_path)
    """

    @staticmethod
    def global_store(store_cls: type[T]) -> T:
        """Create a store backed by the global intent.db."""
        return store_cls(get_global_engine())

    @staticmethod
    def workspace_store(store_cls: type[T], workspace: Path) -> T:
        """Create a store backed by a specific workspace.db."""
        return store_cls(get_workspace_engine(workspace))
