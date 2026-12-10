"""Repository protocols for data access.

These are structural (duck-typed) protocols — existing stores satisfy them
without needing to inherit or register. The protocols serve as documentation
and enable type-safe dependency injection.
"""

from __future__ import annotations

from typing import Generic, Protocol, TypeVar, runtime_checkable

T = TypeVar("T")
ID = TypeVar("ID", bound=str)


@runtime_checkable
class Repository(Protocol[T, ID]):
    """Minimal contract for entity persistence with string keys.

    All global stores (TaskStore, WorkspaceStore, CronStore, etc.)
    satisfy this protocol via their existing _save/_get/_delete methods
    exposed as save/get/delete.
    """

    def get(self, id: ID) -> T | None: ...
    def save(self, record: T) -> None: ...
    def delete(self, id: ID) -> bool: ...


@runtime_checkable
class WorkspaceRepository(Protocol[T, ID]):
    """Repository scoped to a specific workspace.

    Workspace-scoped stores (SessionManager, ConnectorResultStore)
    are constructed with a workspace path and operate only within
    that workspace's data directory.
    """

    def get(self, id: ID) -> T | None: ...
    def save(self, record: T) -> None: ...
    def delete(self, id: ID) -> bool: ...
