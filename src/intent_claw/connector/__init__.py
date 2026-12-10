"""Connector module — BaseConnector interface, job execution, and management."""

from __future__ import annotations

from .base import BaseConnector
from intent_claw.models.connector import (
    ConnectorConfig,
    ConnectorEvent,
    ConnectorJob,
    EventResult,
    JobStatus,
)
from .executor import ConnectorJobExecutor
from .loader import ConnectorLoader
from .manager import ConnectorManager

__all__ = [
    "BaseConnector",
    "ConnectorConfig",
    "ConnectorEvent",
    "ConnectorJob",
    "ConnectorJobExecutor",
    "ConnectorLoader",
    "ConnectorManager",
    "EventResult",
    "JobStatus",
]
