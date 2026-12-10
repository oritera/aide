"""Typed runtime control scope shared across executor and tool boundaries."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from intent_core.models.node import NodeType
from intent_core.models.types import RuntimeMap


class RuntimeControlScope(BaseModel):
    """Execution-local scope required for structured control handoff."""

    model_config = ConfigDict(extra="forbid")

    channel: str = Field(default="", description="Owning ingress channel")
    session_id: str = Field(default="", description="Owning Aide session ID")
    execution_id: str = Field(default="", description="Current APG execution ID")
    node_id: str = Field(default="", description="Current APG node ID")
    node_name: str = Field(default="", description="Current APG node name")
    node_type: NodeType | None = Field(default=None, description="Current APG node type")
    step: int = Field(default=0, description="Current APG step number")
    evaluate_mode: str = Field(default="", description="Effective evaluate mode for current node")
    workspace_name: str = Field(default="", description="Owning Aide workspace")
    task_id: str = Field(default="", description="Owning Aide task ID")
    task_name: str = Field(default="", description="Owning Aide task name")
    task_tools: list[str] = Field(
        default_factory=list,
        description="Task-declared namespace/toolset whitelist",
    )

    def matches(
        self,
        *,
        execution_id: str,
        channel: str = "",
        session_id: str = "",
    ) -> bool:
        """Return True when this scope belongs to the target runtime execution."""
        if self.execution_id != execution_id:
            return False
        if channel and self.channel and self.channel != channel:
            return False
        if session_id and self.session_id and self.session_id != session_id:
            return False
        return True

    def as_metadata(self) -> RuntimeMap:
        """Return a JSON-safe metadata view."""
        return self.model_dump(mode="json")
