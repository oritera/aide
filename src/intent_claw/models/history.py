"""Typed models for session history views."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class HistoryMessage(BaseModel):
    role: str = ""
    content: str = ""


class SessionTurnMessage(BaseModel):
    message_kind: str = ""
    parts: list[Any] = Field(default_factory=list)


class ExecutionGraphPayload(BaseModel):
    timestamp: str = ""
    execution_id: str = ""
    session_id: str = ""
    event_name: str = ""
    kind: str = ""
    phase: str = ""
    entity_id: str = ""
    parent_id: str | None = None
    node_id: str | None = None
    label: str = ""
    status: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class ExecutionEventView(BaseModel):
    timestamp: str = ""
    execution_id: str = ""
    session_id: str = ""
    event_name: str = ""
    kind: str = ""
    phase: str = ""
    entity_id: str = ""
    parent_id: str | None = None
    node_id: str | None = None
    label: str = ""
    status: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class SessionEventView(BaseModel):
    event_type: str = ""
    session_id: str = ""
    timestamp: str = ""
    data: dict[str, Any] = Field(default_factory=dict)


class MtpToolCallPayload(BaseModel):
    call_id: str = ""
    parent_call_id: str | None = None
    call_depth: int = 0
    namespace: str = ""
    toolset: str = ""
    tool_name: str = ""
    qualified_name: str = ""
    infra_type: str = ""
    cwd: str = ""
    args: list[Any] = Field(default_factory=list)
    kwargs: dict[str, Any] = Field(default_factory=dict)
    result: Any = None
    error: str = ""
    duration_ms: float = 0.0


class MtpToolCallView(BaseModel):
    call_id: str = ""
    parent_call_id: str | None = None
    call_depth: int = 0
    namespace: str = ""
    toolset: str = ""
    tool_name: str = ""
    qualified_name: str = ""
    infra_type: str = ""
    cwd: str = ""
    args: list[Any] = Field(default_factory=list)
    kwargs: dict[str, Any] = Field(default_factory=dict)
    started_at: str = ""
    finished_at: str = ""
    status: str = ""
    result: Any = None
    error: str = ""
    duration_ms: float = 0.0


class ConversationTurnStartPayload(BaseModel):
    turn_id: str = ""
    user_prompt: str = ""


class ConversationTurnCompletePayload(BaseModel):
    turn_id: str = ""


class PartTextPayload(BaseModel):
    turn_id: str = ""
    message_kind: str = ""
    content: str = ""


class SessionHistoryView(BaseModel):
    session: Any = None
    mtp_tool_calls: list[MtpToolCallView] = Field(default_factory=list)
    execution_events: list[ExecutionEventView] = Field(default_factory=list)
    events: list[SessionEventView] = Field(default_factory=list)
