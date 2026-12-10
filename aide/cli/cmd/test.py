"""
Test 命令 - 基于执行历史的单步重放

从 history JSONL 中加载执行上下文，重建目标节点之前的状态，
然后重新执行指定的单个节点。

用法:
    aide test <history.jsonl> <step>
    aide test <history.jsonl> <step> --pattern override.yaml
"""

import asyncio
from pathlib import Path
from typing import Optional, List, Dict, Any

import typer
from rich.console import Console

from intent_core import (
    PatternParser, GraphRunner,
    config_manager, EventBus, SubGraph, Node, NodeType, Edge,
)
from intent_core.models import ExecutionResultEvent
from intent_core.tracing.record import Recorder, EventRecord
from aide.cli.display import AideDisplay, VerboseLevel
from aide.cli.display.event_adapter import EventDisplayAdapter

from .utils import save_event_output


console = Console()


def test_command(
    history_file: Path,
    step: str,
    apg_file: Optional[Path] = None,
    model: Optional[str] = None,
    agent_type: Optional[str] = None,
    verbose_count: int = 0,
    quiet: bool = False,
    output: Optional[Path] = None,
    context_file: Optional[Path] = None,
    debug: bool = False,
):
    """
    基于执行历史的单步重放

    从 history JSONL 加载上下文，重建目标节点之前的状态，
    然后重新执行指定的单个节点。

    Args:
        history_file: 执行历史 JSONL 文件
        step: 要重新执行的节点 ID 或名称
        apg_file: 可选的 Pattern YAML 覆盖（默认从 history 中提取）
        model: AI 模型名称
        agent_type: Agent 类型
    """
    display: AideDisplay | None = None
    try:
        verbose_level = VerboseLevel.from_count(0 if quiet else verbose_count)
        display = AideDisplay(console=console, verbose_level=verbose_level)
        display.show_header(
            "Aide Test",
            "Single-step replay from execution history",
        )

        # 1. 加载历史
        events, errors = Recorder.parse_events(history_file)
        if errors:
            display.logger.important(
                f"[yellow]解析警告: {len(errors)} 行解析失败[/yellow]"
            )
        if not events:
            raise typer.Exit(1)

        # 2. 提取历史数据
        history = _extract_history(events)

        # 3. 加载 APG 图
        graph = _load_graph(history, apg_file)

        # 4. 解析目标节点
        target_node = _resolve_step(graph, step)
        display.logger.important(
            f"[cyan]目标节点:[/cyan] {target_node.id} ({target_node.name})"
        )

        # 5. 重建上下文
        prior_context = _rebuild_context(history, target_node.id)
        _show_context_summary(display, prior_context, history)

        # 6. 构建单节点测试图
        test_graph = _build_single_node_graph(graph, target_node)

        # 7. 配置 agent
        config = config_manager.reload()
        agent_type = agent_type or "pydantic"
        provider = config.providers["default"]
        model = model or provider.model
        full_model_name = f"{provider.provider}:{model}"

        display.show_graph_info(
            graph_name=test_graph.name,
            node_count=len(test_graph.nodes),
            edge_count=sum(len(n.edges) for n in test_graph.nodes),
            agent_type=agent_type,
            full_model_name=full_model_name,
            resume=False,
        )

        # 8. 执行
        event_bus = EventBus(debug=debug)
        from intent_core.executor.factory import create_executor_from_config

        executor_name = None if agent_type in {"", "pydantic"} else agent_type
        agent = create_executor_from_config(
            config,
            executor_name=executor_name,
            event_bus=event_bus,
        )
        adapter = EventDisplayAdapter(display, event_bus)

        result_holder: dict[str, ExecutionResultEvent | None] = {"event": None}

        def _capture_result(event: ExecutionResultEvent) -> None:
            result_holder["event"] = event

        event_bus.subscribe(ExecutionResultEvent, _capture_result)

        executor = GraphRunner(
            graph=test_graph,
            agent=agent,
            event_bus=event_bus,
            context_file=context_file,
            interactive=False,
        )

        # 通过 IntentInput.params 注入 heap（真实还原执行上下文）
        from intent_core import IntentInput
        intent_input = IntentInput(
            user_intent=history.get("user_intent", ""),
            params=dict(prior_context.get("heap", {})),
        )

        asyncio.run(executor.execute(intent_input))
        result_event = result_holder["event"]
        if result_event:
            display.show_execution_result(result_event, test_graph)

        if output and result_event:
            save_event_output(result_event, output, console, "执行结果")

    except FileNotFoundError as e:
        if display:
            display.logger.important(f"[red]文件不存在: {e}[/red]")
        else:
            console.print(f"[red]文件不存在: {e}[/red]")
        raise typer.Exit(1)
    except Exception as e:
        if display:
            display.logger.important(f"[red]执行失败: {e}[/red]")
        else:
            console.print(f"[red]执行失败: {e}[/red]")
        if verbose_count > 0:
            import traceback
            tb = traceback.format_exc()
            if display:
                display.logger.important("\n[dim]详细错误信息:[/dim]")
                display.logger.important(tb)
            else:
                console.print("\n[dim]详细错误信息:[/dim]")
                console.print(tb)
        raise typer.Exit(1)


# ---------------------------------------------------------------------------
# History extraction
# ---------------------------------------------------------------------------

def _extract_history(events: List[EventRecord]) -> Dict[str, Any]:
    """
    从事件列表中提取关键历史数据。

    Returns:
        {
            "graph_definition": {...},   # from ExecutionStartEvent
            "graph_name": str,
            "execution_path": [...],     # from ExecutionResultEvent
            "outputs": {...},            # node_id -> {key: value}
            "heap": {...},
            "user_intent": str,
            "node_responses": {...},     # node_id -> AgentResponse dict
        }
    """
    history: Dict[str, Any] = {
        "graph_definition": None,
        "graph_name": "",
        "execution_path": [],
        "outputs": {},
        "heap": {},
        "user_intent": "",
        "node_responses": {},
    }

    for event in events:
        if event.event_type == "ExecutionStartEvent":
            history["graph_definition"] = event.data.get("graph_definition")
            history["graph_name"] = event.data.get("graph_name", "")

        elif event.event_type == "IntentNodeStartEvent":
            history["user_intent"] = event.data.get("user_intent", "")

        elif event.event_type == "ExecutionResultEvent":
            ctx = event.data.get("context", {})
            history["execution_path"] = event.data.get("execution_path", [])
            history["outputs"] = ctx.get("outputs", {})
            history["heap"] = ctx.get("heap", {})
            history["user_intent"] = (
                ctx.get("user_intent") or history["user_intent"]
            )
            history["node_responses"] = event.data.get("node_responses", {})

    return history


# ---------------------------------------------------------------------------
# Graph loading
# ---------------------------------------------------------------------------

def _load_graph(
    history: Dict[str, Any],
    apg_file: Optional[Path],
) -> SubGraph:
    """加载 Pattern 图：优先使用 --pattern 覆盖，否则从 history 中提取。"""
    if apg_file is not None:
        return PatternParser.parse_file(apg_file)

    graph_def = history.get("graph_definition")
    if not graph_def:
        raise ValueError(
            "历史文件中不包含 graph_definition，请使用 --pattern 指定 Pattern YAML 文件"
        )

    return _graph_from_definition(graph_def)


def _graph_from_definition(graph_def: Dict[str, Any]) -> SubGraph:
    """从 ExecutionStartEvent 中的 graph_definition 重建 SubGraph。"""
    nodes = []
    for n in graph_def.get("nodes", []):
        edges = [
            Edge(to_node=e["to_node"], condition=e.get("condition", ""))
            for e in n.get("edges", [])
        ]
        node = Node(
            id=n["id"],
            type=NodeType(n["type"]),
            name=n["name"],
            prompt=n.get("prompt", ""),
            input=n.get("input"),
            output=n.get("output"),
            exmaple=n.get("example", []),
            edges=edges,
        )
        nodes.append(node)

    return SubGraph(
        name=graph_def.get("name", "restored_graph"),
        description="Restored from execution history",
        nodes=nodes,
        models=graph_def.get("models", {}),
    )


# ---------------------------------------------------------------------------
# Step resolution
# ---------------------------------------------------------------------------

def _resolve_step(graph: SubGraph, step: str) -> Node:
    """解析 step 参数为目标节点（支持 node_id 或 node_name）。"""
    node = graph.get_node_by_id(step)
    if node:
        return node

    matches = [n for n in graph.nodes if n.name == step]
    if not matches:
        available = ", ".join(
            f"{n.id}({n.name})" for n in graph.nodes
        )
        raise ValueError(f"未找到节点: {step}\n可用节点: {available}")
    if len(matches) > 1:
        ids = ", ".join(n.id for n in matches)
        raise ValueError(f"节点名称不唯一: {step} (匹配: {ids})")
    return matches[0]


# ---------------------------------------------------------------------------
# Context reconstruction
# ---------------------------------------------------------------------------

def _rebuild_context(
    history: Dict[str, Any],
    target_node_id: str,
) -> Dict[str, Any]:
    """
    重建目标节点执行前的上下文。

    从 execution_path 中找到 target_node_id 之前的所有节点，
    收集它们的 outputs 到 heap 中。
    """
    execution_path = history.get("execution_path", [])
    all_outputs = history.get("outputs", {})
    all_heap = history.get("heap", {})

    # 找到 target 在 execution_path 中的位置
    prior_nodes: List[str] = []
    if target_node_id in execution_path:
        idx = execution_path.index(target_node_id)
        prior_nodes = execution_path[:idx]
    else:
        # target 不在 path 中，使用所有已有输出
        prior_nodes = list(execution_path)

    # 收集 prior nodes 的 outputs
    prior_outputs: Dict[str, Dict[str, Any]] = {}
    prior_heap: Dict[str, Any] = {}

    for node_id in prior_nodes:
        if node_id in all_outputs:
            prior_outputs[node_id] = all_outputs[node_id]
            # outputs 中的每个 key 也会在 heap 中
            for key, value in all_outputs[node_id].items():
                prior_heap[key] = value

    # 合并 history heap 中的额外数据（如 initial params）
    # 但 prior_heap 中已有的优先
    merged_heap = dict(all_heap)
    merged_heap.update(prior_heap)

    return {
        "outputs": prior_outputs,
        "heap": merged_heap,
        "prior_nodes": prior_nodes,
    }


def _show_context_summary(
    display: AideDisplay,
    prior_context: Dict[str, Any],
    history: Dict[str, Any],
) -> None:
    """显示重建的上下文摘要。"""
    prior_nodes = prior_context.get("prior_nodes", [])
    heap_keys = list(prior_context.get("heap", {}).keys())

    if prior_nodes:
        path_str = " -> ".join(prior_nodes)
        display.logger.important(f"[dim]前置路径:[/dim] {path_str}")
    if heap_keys:
        display.logger.important(
            f"[dim]注入 heap:[/dim] {', '.join(heap_keys)}"
        )


# ---------------------------------------------------------------------------
# Single-node test graph
# ---------------------------------------------------------------------------

def _build_single_node_graph(
    graph: SubGraph,
    target_node: Node,
) -> SubGraph:
    """
    构建包含单个目标节点的测试图。

    结构: __test_intent__ -> target_node -> __test_result__
    """
    id_set = {n.id for n in graph.nodes}
    intent_id = _unique_id(id_set, "__test_intent__")
    result_id = _unique_id(id_set | {intent_id}, "__test_result__")

    test_intent = Node(
        id=intent_id,
        type=NodeType.INTENTION,
        name="Test Intention",
        prompt="测试入口节点：直接传递上下文到目标节点。",
        edges=[Edge(to_node=target_node.id, condition="执行目标节点")],
    )

    test_result = Node(
        id=result_id,
        type=NodeType.RESULT,
        name="Test Result",
        prompt="测试结果节点：汇总本次测试执行的输出。",
        edges=[],
    )

    # 复制目标节点，修改出边指向 test_result
    test_node = target_node.model_copy(deep=True)
    if target_node.type == NodeType.EVALUATION:
        # evaluation 保留原始边（用于 branch 判断），但也加一条到 result
        test_node.edges = [
            Edge(to_node=result_id, condition="测试结束")
        ]
    else:
        test_node.edges = [
            Edge(to_node=result_id, condition="测试结束")
        ]

    return SubGraph(
        name=f"{graph.name}_test_{target_node.id}",
        description=f"Single-step test for node: {target_node.id}",
        nodes=[test_intent, test_node, test_result],
        models=dict(graph.models),
        metadata={
            "source_graph": graph.name,
            "target_node": target_node.id,
        },
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _unique_id(existing: set, base: str) -> str:
    if base not in existing:
        return base
    idx = 1
    while f"{base}_{idx}" in existing:
        idx += 1
    return f"{base}_{idx}"
