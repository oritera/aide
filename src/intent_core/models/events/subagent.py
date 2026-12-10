"""Subagent lifecycle events — recorded in the *parent* session JSONL.

These events track the lifecycle of child agents spawned by a parent agent.
The child agent's own execution events go into its own session JSONL
(keyed by child session_id). The parent session records these
lifecycle events so that session replay can show delegation history.

All fields are primitive types (str/float) to maintain the intent_core
rule of zero runtime imports from intent_claw.
"""

from __future__ import annotations

from pydantic import Field

from intent_core.models.events._base import RuntimeEvent

__all__ = [
    "SubagentSpawnedEvent",
    "SubagentStatusEvent",
    "SubagentResultEvent",
]


class SubagentSpawnedEvent(RuntimeEvent):
    """Child agent created — published when spawn() is called."""

    session_id: str = Field(..., description="Child session identifier")
    parent_session_id: str = Field(default="", description="Parent session identifier")
    role: str = Field(default="", description="Role name mapped to task")
    description: str = Field(default="", description="Human-readable task description")
    spec_json: str = Field(default="", description="SubagentSpec serialized as JSON")


class SubagentStatusEvent(RuntimeEvent):
    """Child agent status change — running, completed, failed, etc."""

    session_id: str = Field(..., description="Child session identifier")
    parent_session_id: str = Field(default="", description="Parent session identifier")
    status: str = Field(..., description="running|completed|failed|timed_out|cancelled")


class SubagentResultEvent(RuntimeEvent):
    """Child agent finished — carries key fields from AgentResponse."""

    session_id: str = Field(..., description="Child session identifier")
    parent_session_id: str = Field(default="", description="Parent session identifier")
    status: str = Field(..., description="Final status")
    # Extracted from AgentResponse — no need for a separate SubagentResult model
    summary: str = Field(default="", description="AgentResponse.summary")
    message: str = Field(default="", description="AgentResponse.message (truncated)")
    error: str = Field(default="", description="AgentResponse.error")
    elapsed_seconds: float = Field(default=0.0, description="Wall-clock execution time")
