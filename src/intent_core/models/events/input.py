from __future__ import annotations

from typing import ClassVar

from pydantic import Field

from intent_core.models.events._base import BaseEvent, EventType
from intent_core.models.types import RuntimeMap

__all__ = [
    "InputEvent",
    "UserInputEvent",
    "ParamInputEvent",
    "AbortInputEvent",
    "SkipInputEvent",
]


class InputEvent(BaseEvent):
    """外部输入事件基类 - 反向通道，用于接收外部输入"""
    event_type: ClassVar[EventType] = EventType.INPUT


class UserInputEvent(InputEvent):
    """用户文本输入事件"""
    content: str = Field(..., description="用户输入内容")
    target_node_id: str | None = Field(None, description="目标节点ID（None表示当前节点）")
    source: str = Field(default="cli", description="输入来源（cli/web/api）")


class ParamInputEvent(InputEvent):
    """参数注入事件"""
    params: RuntimeMap = Field(..., description="要注入的参数")
    target_node_id: str | None = Field(None, description="目标节点ID")
    source: str = Field(default="cli", description="输入来源")


class AbortInputEvent(InputEvent):
    """中止执行事件"""
    reason: str | None = Field(None, description="中止原因")
    source: str = Field(default="cli", description="输入来源")


class SkipInputEvent(InputEvent):
    """跳过当前节点事件"""
    source: str = Field(default="cli", description="输入来源")
