"""Connector interfaces and BaseConnector ABC."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from intent_claw.models.connector import (
    ConnectorConfig,
    ConnectorEvent,
    ConnectorInfo,
    ConnectorJob,
    ConnectorJobCompleteEvent,
    ConnectorJobProgressEvent,
    ConnectorJobStartEvent,
    EventResult,
    JobInfo,
    JobStatus,
)

# Re-export for backwards compatibility
__all__ = [
    "BaseConnector",
    "ConnectorConfig",
    "ConnectorEvent",
    "ConnectorInfo",
    "ConnectorJob",
    "ConnectorJobCompleteEvent",
    "ConnectorJobProgressEvent",
    "ConnectorJobStartEvent",
    "EventResult",
    "JobInfo",
    "JobStatus",
]


if TYPE_CHECKING:
    from intent_claw.ingress.gateway import ExecutionGateway


class BaseConnector(ABC):
    """User implements this interface. Place in workspace/connectors/*.py."""

    config: ConnectorConfig

    @property
    def name(self) -> str:
        return self.config.name

    async def start(self, gateway: "ExecutionGateway") -> None:
        """Start the connector. Subclasses override as needed."""

    async def stop(self) -> None:
        """Stop the connector. Subclasses override as needed."""

    @abstractmethod
    async def fetch(self) -> list[ConnectorEvent]:
        """Fetch data from a source and return a list of standard events."""
        ...

    async def on_complete(self, job: ConnectorJob) -> None:
        """Optional callback: invoked after a batch completes."""
