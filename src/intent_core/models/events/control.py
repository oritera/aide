from __future__ import annotations

from pydantic import Field

from intent_core.models.events._base import RuntimeEvent
from intent_core.models.runtime_control import RuntimeControlScope

__all__ = [
    "UserAbortEvent",
    "SkipNodeEvent",
    "PauseProgressEvent",
    "ResumeProgressEvent",
]


class UserAbortEvent(RuntimeEvent):
    """用户中止事件"""
    reason: str | None = Field(None, description="中止原因")


class SkipNodeEvent(RuntimeEvent):
    """跳过节点事件"""
    node_name: str = Field(..., description="节点名称")


class PauseProgressEvent(RuntimeEvent):
    """暂停进度事件"""
    pass



class ResumeProgressEvent(RuntimeEvent):
    """恢复进度事件"""
    pass


