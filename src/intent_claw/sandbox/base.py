"""Sandbox abstractions: ABC and configuration."""

from __future__ import annotations

from abc import ABC, abstractmethod

from intent_claw.models.sandbox import ExecResult, SandboxConfig, WorkspaceMount


class Sandbox(ABC):
    """Container sandbox interface (mirrors moltis Sandbox trait)."""

    @abstractmethod
    async def ensure_ready(self, container_id: str, config: SandboxConfig) -> str:
        """Start container if not already running and return its internal base URL."""

    @abstractmethod
    async def exec(self, container_id: str, command: str) -> ExecResult:
        """Execute a command inside the container."""

    @abstractmethod
    async def cleanup(self, container_id: str) -> None:
        """Stop and remove the container."""

    @abstractmethod
    async def is_running(self, container_id: str) -> bool:
        """Check if container is running."""
