from __future__ import annotations

from pydantic import Field

from intent_core.models.events._base import ErrorCategory, PanicReason, RaiseReason, RuntimeEvent

__all__ = [
    "ErrorEvent",
    "RaiseEvent",
    "PanicEvent",
]


class ErrorEvent(RuntimeEvent):
    """系统错误事件"""
    node_id: str = Field(..., description="节点ID")
    node_name: str = Field(..., description="节点名称")
    message: str = Field(..., description="错误消息")
    category: ErrorCategory = Field(..., description="错误类别")
    exception_type: str | None = Field(None, description="Python 异常类型名称")
    stack_trace: str | None = Field(None, description="Python 异常堆栈跟踪")


class RaiseEvent(RuntimeEvent):
    """可控异常事件"""
    node_id: str = Field(..., description="节点ID")
    node_name: str = Field(..., description="节点名称")
    reason: RaiseReason = Field(..., description="异常原因")
    execution_summary: str = Field(..., description="执行摘要")


class PanicEvent(RuntimeEvent):
    """不可恢复异常事件"""
    node_id: str = Field(..., description="节点ID")
    node_name: str = Field(..., description="节点名称")
    reason: PanicReason = Field(..., description="异常原因")
    message: str = Field(..., description="错误消息")
    stack_trace: str | None = Field(None, description="Python 异常堆栈跟踪")
