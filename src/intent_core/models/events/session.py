from __future__ import annotations

from pydantic import Field

from intent_core.models.types import JsonObject
from intent_core.models.events._base import RuntimeEvent

__all__ = [
    "SessionMetadataEvent",
    "NodeApprovalEvent",
]


class SessionMetadataEvent(RuntimeEvent):
    """Session lifecycle metadata — published at session start and on metadata updates."""
    session_id: str = Field(..., description="Canonical session ID")
    created_at: str = Field(default="", description="Session creation timestamp")
    parent_session_id: str = Field(default="", description="Parent session ID for delegated child sessions")
    task_id: str = Field(default="", description="Associated task ID")
    trigger: str = Field(default="", description="Execution trigger source")
    executor: JsonObject = Field(default_factory=dict, description="Effective executor for this session")


class NodeApprovalEvent(RuntimeEvent):
    """Approval decision event — published for both human and dialectics reviewers."""
    node_id: str = Field(..., description="Reviewed node ID")
    node_name: str = Field(..., description="Reviewed node name")
    verdict: str = Field(..., description="approve | revise | reject")
    reviewer: str = Field(default="human", description="human | dialectics")
    reasoning: str = Field(default="", description="Audit reasoning")
    attempt: int = Field(default=1, description="Review attempt number")
