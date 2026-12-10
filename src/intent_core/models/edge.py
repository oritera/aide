"""
边数据模型

定义APG中的边(转移条件):
- 混合语义: 自然语言条件 + 可选的程序化验证
- 编译时融合: 边条件在节点执行时被编译到prompt中
"""

from __future__ import annotations

from pydantic import BaseModel, Field, ConfigDict

from intent_core.models.types import RuntimeMap


class Edge(BaseModel):
    """
    APG边模型

    形式化定义: E = (φ, v)
    - φ: 转移条件 (condition)
    - v: 可选的验证函数 (validation_fn)
    """

    model_config = ConfigDict(
        arbitrary_types_allowed=True,
        populate_by_name=True  # 允许使用字段名或别名初始化
    )

    to_node: str = Field(..., alias="to", description="目标节点ID")
    condition: str = Field(..., description="转移条件(自然语言表达)")
    validation_fn: str | None = Field(
        None, description="可选的验证函数名称(用于强约束检查)"
    )
    metadata: RuntimeMap = Field(default_factory=dict, description="边的元数据")

    def __str__(self) -> str:
        return f"Edge(-> {self.to_node}: {self.condition[:30]}...)"

    def __repr__(self) -> str:
        return self.__str__()

    def matches(self, context: RuntimeMap) -> bool:
        """
        检查边条件是否匹配当前上下文
        
        注意: 实际的条件匹配由AI模型在运行时执行
        这里只做可选的程序化验证
        """
        if self.validation_fn:
            # TODO: 实现验证函数的动态调用
            # 这里需要一个函数注册表来查找和执行验证函数
            pass
        return True  # 默认情况下,由AI模型决定是否匹配
