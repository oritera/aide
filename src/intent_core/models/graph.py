"""
图数据模型

定义 Pattern 的 SubGraph 结构:
- 节点集合
- 边集合
- 入口和出口约束
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import TYPE_CHECKING
from pydantic import BaseModel, Field, PrivateAttr, field_validator, ConfigDict

from intent_core.models.node import Node, NodeType
from intent_core.models.edge import Edge
from intent_core.models.types import GraphModelDefinition, GraphModels, JsonObject, ModelTypeMap
from intent_core.utils import generate_model_code, sanitize_model_name

if TYPE_CHECKING:
    from mtp.infra.registry import Registry


class SubGraph(BaseModel):
    """
    APG SubGraph模型
    
    形式化定义: SG = (N, E, n_entry, n_exit)
    - N: 节点集合 (nodes)
    - E: 边集合 (edges)
    - n_entry: 唯一的意图节点(入口)
    - n_exit: 结果节点集合(可能多个出口)
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str = Field(..., description="SubGraph名称")
    description: str = Field(..., description="SubGraph描述")
    template: str | None = Field(default=None, description="Pattern模板标识")
    negation: int = Field(default=0, description="dialectics 反思重试次数上限")
    max_steps: int = Field(default=0, description="最大执行步数上限 (0 = 无限制)")
    nodes: list[Node] = Field(..., description="节点列表")
    models: GraphModels = Field(
        default_factory=dict, description="共享模型定义(JSON Schema 或 Model 类型)"
    )
    model_types: ModelTypeMap = Field(
        default_factory=dict,
        exclude=True,
        description="编译后的模型类型",
    )
    model_codes: dict[str, str] = Field(
        default_factory=dict,
        exclude=True,
        description="模型代码缓存",
    )
    infra: str | None = Field(default=None, description="infra.yaml 路径")
    metadata: JsonObject = Field(default_factory=dict, description="元数据")

    _registry: Registry | None = PrivateAttr(default=None)

    @field_validator("nodes")
    @classmethod
    def validate_nodes(cls, nodes: list[Node]) -> list[Node]:
        """验证节点列表"""
        if not nodes:
            raise ValueError("SubGraph必须至少包含一个节点")

        # 检查节点ID唯一性
        node_ids = [n.id for n in nodes]
        if len(node_ids) != len(set(node_ids)):
            raise ValueError("节点ID必须唯一")

        # 检查必须有且仅有一个Intention节点
        intent_nodes = [n for n in nodes if n.type == NodeType.INTENTION]
        if len(intent_nodes) == 0:
            raise ValueError("SubGraph必须有一个Intention节点作为入口")
        if len(intent_nodes) > 1:
            raise ValueError("SubGraph只能有一个Intention节点")

        return nodes

    @property
    def entry_node(self) -> Node:
        """获取唯一的意图节点(入口)"""
        intent_nodes = [n for n in self.nodes if n.type == NodeType.INTENTION]
        return intent_nodes[0]

    @property
    def result_nodes(self) -> list[Node]:
        """获取所有结果节点(出口)"""
        return [n for n in self.nodes if n.type == NodeType.RESULT]

    def get_node_by_id(self, node_id: str) -> Node | None:
        """根据ID获取节点"""
        for node in self.nodes:
            if node.id == node_id:
                return node
        return None

    def get_outgoing_edges(self, node_id: str) -> list[Edge]:
        """获取从指定节点出发的所有边"""
        node = self.get_node_by_id(node_id)
        return node.edges if node else []

    def get_incoming_edges(self, node_id: str) -> list[Edge]:
        """获取指向指定节点的所有边"""
        incoming = []
        for node in self.nodes:
            for edge in node.edges:
                if edge.to_node == node_id:
                    incoming.append(edge)
        return incoming

    def get_model(self, name: str) -> GraphModelDefinition | None:
        """获取共享模型定义"""
        return self.models.get(name)

    def get_model_type(self, name: str) -> type[BaseModel] | None:
        return self.model_types.get(name)

    def get_model_schema(self, name: str) -> JsonObject | None:
        model_cls = self.model_types.get(name)
        if model_cls is None:
            return None
        return model_cls.model_json_schema()

    def get_model_code(self, name: str) -> str | None:
        return self.model_codes.get(name)

    def build_models(self) -> None:
        """构建所有需要的模型（共享模型）"""
        for name, schema in self.models.items():
            model_name = sanitize_model_name(name)
            self._register_model(model_name, schema)

    def build_registry(self, base_path: Path | None = None) -> Registry | None:
        """Build a Registry from this graph's infra config.

        Args:
            base_path: Base directory for resolving relative infra paths.

        Returns:
            A new Registry populated with tools from infra.yaml, or None
            if ``self.infra`` is not set.
        """
        if not self.infra:
            return None

        from mtp.infra.models import load_infra
        from mtp.core.loader import load_all
        from intent_core.runtime.builtin_registry import clone_builtin_registry

        infra_path = Path(self.infra)
        if not infra_path.is_absolute() and base_path is not None:
            infra_path = base_path / infra_path
        infra_path = infra_path.resolve()

        infra_manager = load_infra(infra_path)
        new_registry = clone_builtin_registry()
        load_all(
            infra_manager,
            registry=new_registry,
            base=infra_path.parent,
            include_dynamic=False,
        )

        self._registry = new_registry
        return new_registry

    @property
    def registry(self) -> Registry | None:
        """Return the isolated registry, if one has been built."""
        return self._registry

    def _register_model(self, name: str, schema: GraphModelDefinition) -> None:
        if name in self.model_types:
            return
        if isinstance(schema, type) and issubclass(schema, BaseModel):
            self.model_types[name] = schema
            self.model_codes[name] = ""
            return
        if not isinstance(schema, dict):
            return
        try:
            model_code = generate_model_code(schema, class_name=name)
        except Exception:
            return
        if not model_code:
            return
        module_name = f"apg_model_{sanitize_model_name(name)}"
        module = types.ModuleType(module_name)
        sys.modules[module_name] = module
        exec(model_code, module.__dict__, module.__dict__)
        model_cls = module.__dict__.get(name)
        if isinstance(model_cls, type) and issubclass(model_cls, BaseModel):
            self.model_types[name] = model_cls
            self.model_codes[name] = model_code

    def validate_structure(self) -> list[str]:
        """
        验证图结构的完整性
        
        Returns:
            错误信息列表,如果为空则表示验证通过
        """
        errors = []
        node_ids = {n.id for n in self.nodes}

        # 验证边的引用有效性
        for node in self.nodes:
            for edge in node.edges:
                if edge.to_node not in node_ids:
                    errors.append(f"边引用了不存在的目标节点: {edge.to_node}")

        # AI-first: any non-RESULT node can have multiple outgoing edges.
        # Routing is decided by EvalNode via decision tool + mailbox at runtime.

        # 验证Intention节点没有入边
        entry_incoming = self.get_incoming_edges(self.entry_node.id)
        if entry_incoming:
            errors.append(f"Intention节点{self.entry_node.id}不应该有入边")

        # 验证Result节点没有出边
        for result_node in self.result_nodes:
            outgoing = self.get_outgoing_edges(result_node.id)
            if outgoing:
                errors.append(f"Result节点{result_node.id}不应该有出边")

        return errors

    def to_mermaid(self) -> str:
        """生成Mermaid图表示(用于可视化)"""
        lines = ["graph TB"]

        # 添加节点
        for node in self.nodes:
            shape = self._get_node_shape(node.type)
            lines.append(f"    {node.id}{shape[0]}{node.name}{shape[1]}")

        # 添加边
        for node in self.nodes:
            for edge in node.edges:
                condition = edge.condition[:30] + "..." if len(edge.condition) > 30 else edge.condition
                lines.append(f"    {node.id} -->|{condition}| {edge.to_node}")

        return "\n".join(lines)

    @staticmethod
    def _get_node_shape(node_type: NodeType) -> tuple[str, str]:
        """获取节点在Mermaid中的形状"""
        shapes = {
            NodeType.INTENTION: ("[", "]"),
            NodeType.ACTION: ("[", "]"),
            NodeType.EVALUATION: ("{", "}"),
            NodeType.RESULT: ("([", "])"),
        }
        return shapes.get(node_type, ("[", "]"))

    def __str__(self) -> str:
        edge_count = sum(len(n.edges) for n in self.nodes)
        return f"SubGraph({self.name}: {len(self.nodes)} nodes, {edge_count} edges)"
