"""Shared resource loader protocols for intent_claw."""

from __future__ import annotations

from typing import Protocol, TypeVar, runtime_checkable

T_co = TypeVar("T_co", covariant=True)


@runtime_checkable
class ResourceDiscoverer(Protocol[T_co]):
    """Protocol for workspace resource loaders (patterns, skills, connectors)."""

    def discover(self) -> None: ...
    def get(self, name: str) -> T_co | None: ...
    def items(self) -> dict[str, T_co]: ...
