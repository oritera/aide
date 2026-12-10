"""Unified data access abstractions for intent_claw stores."""

from intent_claw.data.protocol import Repository, WorkspaceRepository
from intent_claw.data.factory import StoreFactory

__all__ = [
    "Repository",
    "WorkspaceRepository",
    "StoreFactory",
]
