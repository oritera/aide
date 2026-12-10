from __future__ import annotations

from typing import Literal

from pydantic import Field

from intent_core.models.events._base import RuntimeEvent
from intent_core.models.types import RuntimeMap

__all__ = [
    "IntentKind",
    "IntentPhase",
    "IntentEvent",
    "FactEvent",
    "GoalEvent",
    "MtpToolCallStartEvent",
    "MtpToolCallCompleteEvent",
    "ExecutionGraphEvent",
]


IntentKind = Literal["action", "eval", "sequence", "parallel", "branch"]
IntentPhase = Literal["start", "end"]


class IntentEvent(RuntimeEvent):
    """Intent execution start/end event."""
    intent_id: str = Field(..., description="Intent node ID")
    name: str = Field(..., description="Intent node name")
    kind: IntentKind = Field(..., description="Intent kind")
    phase: IntentPhase = Field(..., description="Phase: start or end")
    detail: RuntimeMap = Field(default_factory=dict, description="Context per kind")


class FactEvent(RuntimeEvent):
    """A fact was produced."""
    intent_id: str = Field(..., description="Intent node ID that produced the fact")
    name: str = Field(..., description="Intent node name")
    fact: str = Field(..., description="The primary fact produced")
    facts: list[str] = Field(default_factory=list, description="All facts produced")


class GoalEvent(RuntimeEvent):
    """Pursue loop status event."""
    goal_id: str = Field(..., description="Goal intent node ID")
    name: str = Field(..., description="Goal intent node name")
    iteration: int = Field(..., description="Current loop iteration (0-based)")
    missing: list[str] = Field(default_factory=list, description="Missing facts")
    satisfied: bool = Field(default=False, description="Whether the goal is satisfied")


class MtpToolCallStartEvent(RuntimeEvent):
    """Inner MTP tool invocation started."""

    call_id: str = Field(..., description="Unique tool call ID")
    parent_call_id: str | None = Field(default=None, description="Parent tool call ID")
    call_depth: int = Field(default=0, description="Nested call depth")
    namespace: str = Field(default="", description="Tool namespace")
    toolset: str = Field(default="", description="Toolset name")
    tool_name: str = Field(default="", description="Tool name")
    qualified_name: str = Field(default="", description="Qualified tool name")
    infra_type: str = Field(default="", description="Infra type")
    cwd: str = Field(default="", description="Execution cwd")
    args: list[object] = Field(default_factory=list, description="Positional arguments snapshot")
    kwargs: RuntimeMap = Field(default_factory=dict, description="Keyword arguments snapshot")
    channel: str = Field(default="", description="Owning channel")
    session_id: str = Field(default="", description="Owning session ID")


class MtpToolCallCompleteEvent(RuntimeEvent):
    """Inner MTP tool invocation completed."""

    call_id: str = Field(..., description="Unique tool call ID")
    parent_call_id: str | None = Field(default=None, description="Parent tool call ID")
    call_depth: int = Field(default=0, description="Nested call depth")
    namespace: str = Field(default="", description="Tool namespace")
    toolset: str = Field(default="", description="Toolset name")
    tool_name: str = Field(default="", description="Tool name")
    qualified_name: str = Field(default="", description="Qualified tool name")
    infra_type: str = Field(default="", description="Infra type")
    cwd: str = Field(default="", description="Execution cwd")
    args: list[object] = Field(default_factory=list, description="Positional arguments snapshot")
    kwargs: RuntimeMap = Field(default_factory=dict, description="Keyword arguments snapshot")
    result: object | None = Field(default=None, description="Tool result snapshot")
    error: str = Field(default="", description="Tool error summary")
    duration_ms: int = Field(default=0, description="Tool call duration")
    channel: str = Field(default="", description="Owning channel")
    session_id: str = Field(default="", description="Owning session ID")


class ExecutionGraphEvent(RuntimeEvent):
    """Unified execution graph event for rich UI rendering."""

    execution_id: str = Field(..., description="Execution trace identifier")
    session_id: str = Field(..., description="Canonical session identifier")
    timestamp: str = Field(..., description="Event timestamp")
    event_name: str = Field(..., description="Stable event name, e.g. node.started")
    kind: str = Field(..., description="execution | node | tool | skill | hitl")
    phase: str = Field(..., description="started | completed | requested | resolved")
    entity_id: str = Field(..., description="Stable entity identifier within one execution")
    parent_id: str | None = Field(default=None, description="Parent entity identifier")
    node_id: str | None = Field(default=None, description="Owning pattern node identifier")
    label: str = Field(default="", description="Human-readable label")
    status: str = Field(default="", description="running | completed | pending | error")
    data: RuntimeMap = Field(default_factory=dict, description="Structured event payload")
