from __future__ import annotations

from pydantic import Field

from intent_core.models.agent import AgentResponse
from intent_core.models.events._base import RuntimeEvent
from intent_core.models.types import RuntimeMap

__all__ = [
    "NodeStartEvent",
    "NodeInputEvent",
    "NodeOutputEvent",
    "IntentNodeStartEvent",
    "IntentNodeResultEvent",
]


# ==================== Node Events (Runtime) ====================
# StepUpdateEvent 已合并入 NodeStartEvent（prev_node/next_node 用于进度与跳转展示）

class NodeStartEvent(RuntimeEvent):
    """节点开始执行事件。step/total 在 intent_core 步进执行时有意义；在 intent_lang 快速路径等场景可能为 0。"""
    node_id: str = Field(..., description="节点ID")
    node_name: str = Field(..., description="节点名称")
    node_type: str = Field(..., description="节点类型")
    step: int = Field(..., description="当前步骤")
    total: int = Field(..., description="总步骤")
    prev_node: str | None = Field(None, description="前一个节点（仅 intent_core 步进时可能有值）")
    next_node: str | None = Field(None, description="下一个节点（仅 intent_core 步进时可能有值）")


class NodeInputEvent(RuntimeEvent):
    """节点输入事件"""
    node_id: str = Field(..., description="节点ID")
    prompt: str = Field(..., description="Prompt 文本")


class NodeOutputEvent(RuntimeEvent):
    """节点输出事件"""
    node_id: str = Field(..., description="节点ID")
    output: AgentResponse = Field(..., description="Agent 响应（AgentResponse 模型）")


# ==================== IntentNode Events (Runtime) ====================
# 起始节点：Supervisor FSM 的入口节点，负责接收自然语言输入并执行入口 Intention（意图解析）

class IntentNodeStartEvent(RuntimeEvent):
    """起始节点开始处理事件（IntentNode 生命周期）"""
    user_intent: str = Field(..., description="用户意图输入")


class IntentNodeResultEvent(RuntimeEvent):
    """起始节点处理结果事件（IntentNode 生命周期）"""
    success: bool = Field(..., description="是否成功")
    params: RuntimeMap = Field(default_factory=dict, description="提取的参数")
    reasoning: str = Field("", description="推理过程")
    error_message: str | None = Field(None, description="错误消息")
