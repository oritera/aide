from __future__ import annotations

from typing import Literal

from pydantic import Field

from intent_core.models.agent import AgentResponse, BlockingRecord
from intent_core.models.events._base import RuntimeEvent
from intent_core.models.types import JsonObject, RuntimeMap

__all__ = [
    "ExecutionStartEvent",
    "ExecutionCompleteEvent",
    "ExecutionResultEvent",
]


class ExecutionStartEvent(RuntimeEvent):
    """执行开始事件"""
    graph_name: str = Field(..., description="图名称")
    total_steps: int = Field(..., description="总步骤数")
    graph_definition: JsonObject | None = Field(
        default=None, description="完整的图定义(用于 review --web 恢复)"
    )


class ExecutionCompleteEvent(RuntimeEvent):
    """执行完成事件"""
    step_count: int = Field(..., description="执行步骤数")
    success: bool = Field(..., description="是否成功")
    error_message: str | None = Field(None, description="错误消息")
    status: Literal["completed", "failed", "suspended"] = Field(
        default="completed",
        description="Typed runtime state for completed execution attempts.",
    )


class ExecutionResultEvent(RuntimeEvent):
    """执行结果事件 - 包含完整的执行结果"""
    success: bool = Field(..., description="执行是否成功")
    status: Literal["completed", "failed", "suspended"] = Field(
        default="completed",
        description="Typed runtime state for replay/resume consumers.",
    )
    message: str | None = Field(default=None, description="最终自然语言输出")
    final_block: BlockingRecord | None = Field(default=None, description="最终成功代码块")
    context: RuntimeMap = Field(default_factory=dict, description="执行上下文")
    execution_path: list[str] = Field(default_factory=list, description="执行路径")
    node_responses: dict[str, AgentResponse] = Field(default_factory=dict, description="节点响应")
    session_id: str = Field(..., description="会话ID")
    context_file: str = Field(..., description="上下文文件路径")
