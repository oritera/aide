"""
节点数据模型

定义APG中的四种节点类型:
- Intention Node: 意图节点,图的唯一入口点
- Action Node: 行动节点,执行具体操作
- Evaluation Node: 评估节点,结果验证和路径选择
- Result Node: 结果节点,图的出口点
"""

from __future__ import annotations

from enum import Enum
from typing import Any
from pydantic import BaseModel, Field, ConfigDict, AliasChoices

from intent_core.models.edge import Edge

class NodeType(str, Enum):
    """节点类型枚举"""

    INTENTION = "intention"
    ACTION = "action"
    EVALUATION = "evaluation"
    RESULT = "result"


class Node(BaseModel):
    """
    APG节点模型
    
    形式化定义: N = (T, P, C)
    - T: 节点类型 (type)
    - P: 提示模板 (prompt)
    - C: 上下文依赖 (通过全局上下文树隐式管理)
    """

    model_config = ConfigDict(use_enum_values=False)

    id: str = Field(..., description="节点唯一标识符")
    type: NodeType = Field(..., description="节点类型")
    name: str = Field(..., description="节点可读名称")
    prompt: str = Field(..., description="提示模板,定义节点的执行语义")
    input: dict[str, str] | None = Field(
        None,
        description="输入参数名与模型名映射",
        validation_alias=AliasChoices("input", "input_schema"),
    )
    output: dict[str, str] | None = Field(
        None, description="输出参数名与模型名映射"
    )
    edges: list[Edge] = Field(
        default_factory=list,
        validation_alias=AliasChoices("edge", "edges"),
        description="节点内边列表"
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict, description="节点元数据(用于扩展)"
    )

    def __str__(self) -> str:
        return f"Node({self.type.value}:{self.id}:{self.name})"

    def __repr__(self) -> str:
        return self.__str__()

