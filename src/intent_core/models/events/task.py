from __future__ import annotations

from pydantic import Field

from intent_core.models.events._base import RuntimeEvent
from intent_core.models.types import RuntimeMap

__all__ = [
    "TaskCustomEvent",
]


class TaskCustomEvent(RuntimeEvent):
    """Dynamic task event — carries arbitrary data for frontend rendering via SSE."""
    task_name: str = Field(default="", description="Owning task name")
    event_name: str = Field(default="", description="Custom event name for frontend dispatch")
    data: RuntimeMap = Field(default_factory=dict, description="Arbitrary event payload")
