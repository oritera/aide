"""
图结构验证器

验证APG图的结构完整性和语义正确性
"""

from __future__ import annotations

from intent_core.models.graph import SubGraph

class GraphValidator:
    """图结构验证器"""

    @staticmethod
    def validate(graph: SubGraph) -> list[str]:
        """
        验证图结构的合法性
        
        Args:
            graph: 要验证的SubGraph
            
        Returns:
            错误信息列表,如果为空则表示验证通过
        """
        errors = []

        # 使用SubGraph自带的验证
        errors.extend(graph.validate_structure())

        # 额外的语义验证
        errors.extend(GraphValidator._validate_reachability(graph))
        errors.extend(GraphValidator._validate_output_models(graph))
        errors.extend(GraphValidator._validate_input_models(graph))

        return errors

    @staticmethod
    def _validate_reachability(graph: SubGraph) -> list[str]:
        """
        验证所有节点都可从入口节点到达
        
        Args:
            graph: SubGraph对象
            
        Returns:
            错误信息列表
        """
        errors = []
        entry_node = graph.entry_node
        reachable = GraphValidator._get_reachable_nodes(graph, entry_node.id)

        all_node_ids = {n.id for n in graph.nodes}
        unreachable = all_node_ids - reachable

        if unreachable:
            errors.append(f"以下节点从入口节点不可达: {', '.join(unreachable)}")

        return errors

    @staticmethod
    def _get_reachable_nodes(graph: SubGraph, start_node_id: str) -> set[str]:
        """
        获取从指定节点可达的所有节点(BFS)
        
        Args:
            graph: SubGraph对象
            start_node_id: 起始节点ID
            
        Returns:
            可达节点ID集合
        """
        reachable = set()
        queue = [start_node_id]

        while queue:
            current = queue.pop(0)
            if current in reachable:
                continue

            reachable.add(current)
            outgoing = graph.get_outgoing_edges(current)
            for edge in outgoing:
                if edge.to_node not in reachable:
                    queue.append(edge.to_node)

        return reachable

    @staticmethod
    def _validate_output_models(graph: SubGraph) -> list[str]:
        """
        验证所有 output 模型是否存在
        """
        errors: list[str] = []

        for node in graph.nodes:
            if not node.output:
                continue
            for param_name, model_name in node.output.items():
                if not GraphValidator._model_exists(graph, model_name):
                    errors.append(
                        f"节点 {node.id} 的 output 参数 {param_name} 引用了不存在的模型: {model_name}"
                    )

        return errors

    @staticmethod
    def _validate_input_models(graph: SubGraph) -> list[str]:
        """验证所有 input 模型是否存在"""
        errors: list[str] = []

        for node in graph.nodes:
            if not node.input:
                continue
            for param_name, model_name in node.input.items():
                if not GraphValidator._model_exists(graph, model_name):
                    errors.append(
                        f"节点 {node.id} 的 input 参数 {param_name} 引用了不存在的模型: {model_name}"
                    )

        return errors

    @staticmethod
    def _model_exists(graph: SubGraph, model_name: str) -> bool:
        return graph.get_model(model_name) is not None or graph.get_model_type(model_name) is not None

