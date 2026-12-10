from __future__ import annotations

from enum import Enum
from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from intent_core.models.types import JsonObject


__all__ = [
    "EventType",
    "RaiseReason",
    "ErrorCategory",
    "PanicReason",
    "MessageKind",
    "EventRequestContext",
    "BaseEvent",
    "RuntimeEvent",
    "AgentEvent",
]


# ==================== 事件类型枚举 ====================

class EventType(str, Enum):
    """事件类型枚举"""
    RUNTIME = "runtime"       # 运行时事件（会记录）
    AGENT = "agent"           # Agent 对话事件（会记录）
    INPUT = "input"           # 外部输入事件（反向通道）


class RaiseReason(str, Enum):
    """Raise 异常原因。

    - ``PATH_EXHAUSTED``: 无可用路径，pattern 结束。
    - ``SUSPENDED``: runtime 主动挂起，等待外部输入（HITL 审批到位后 resume）。
    - ``EARLY_EXIT``: AI 自主早退（预留给 AI 侧工具，pattern 流程不主动使用）。
    - ``STRATEGY_ADJUSTMENT``: 策略需要调整。
    """
    PATH_EXHAUSTED = "path_exhausted"
    SUSPENDED = "suspended"
    EARLY_EXIT = "early_exit"
    STRATEGY_ADJUSTMENT = "strategy_adjustment"


class ErrorCategory(str, Enum):
    """Error异常类别"""
    TOOL_EXECUTION = "tool_execution"
    CONTEXT_MANAGEMENT = "context_management"
    AI_INVOCATION = "ai_invocation"
    RESOURCE_LIMIT = "resource_limit"


class PanicReason(str, Enum):
    """Panic异常原因"""
    APG_DEFINITION_ERROR = "apg_definition_error"
    RUNTIME_INTERNAL_ERROR = "runtime_internal_error"
    SECURITY_VIOLATION = "security_violation"
    CRITICAL_RESOURCE_FAILURE = "critical_resource_failure"

class MessageKind(str, Enum):
    """Message kind aligned with pydantic-ai"""
    REQUEST = "request"
    RESPONSE = "response"


# ==================== 事件基类和分组 ====================


class EventRequestContext(BaseModel):
    """Typed request context snapshot bound to an event."""

    model_config = ConfigDict(extra="forbid")

    channel: str = ""
    session_id: str = ""
    task_id: str = ""
    trigger: str = ""
    workspace_name: str = ""
    task_name: str = ""
    task_pattern: str = ""
    metadata: JsonObject = Field(default_factory=dict)
    publish_outbound: bool = False

class BaseEvent(BaseModel):
    """所有事件的基类"""
    model_config = ConfigDict(arbitrary_types_allowed=True)

    event_type: ClassVar[EventType] = EventType.RUNTIME  # 默认为运行时事件
    durable: ClassVar[bool] = True
    _request_context: EventRequestContext | None = PrivateAttr(default=None)

    @property
    def request_context(self) -> EventRequestContext | None:
        return self._request_context

    def bind_request_context(self, context: EventRequestContext | None) -> None:
        self._request_context = context


class RuntimeEvent(BaseEvent):
    """运行时事件 - 会记录到 context"""
    event_type: ClassVar[EventType] = EventType.RUNTIME


class AgentEvent(BaseEvent):
    """Agent 对话事件 - 会记录到 context"""
    event_type: ClassVar[EventType] = EventType.AGENT
