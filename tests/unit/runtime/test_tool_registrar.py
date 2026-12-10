from __future__ import annotations

import pytest

from mtp.infra.registry import Registry

from intent_core.executor.base import Executor
from intent_core.models.agent import AgentResponse
from intent_core.models.edge import Edge
from intent_core.models.graph import SubGraph
from intent_core.models.node import Node, NodeType
from intent_core.prompting import PromptCompiler
from intent_core.runtime import tool_registrar
from intent_core.runtime.context import IntentContext
from intent_core.runtime.event import EventBus
from intent_core.runtime.oracle_function import OracleFunction
from intent_core.runtime.state import SupervisorDeps
from intent_core.models.types import ToolPolicy


class _FakeExecutor(Executor):
    async def run(self, prompt: str, **kwargs) -> AgentResponse:
        raise AssertionError("executor.run should not be called in tool surface tests")


class _CaptureExecutor(Executor):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict[str, object]] = []

    async def run(self, prompt: str, **kwargs) -> AgentResponse:
        self.calls.append({"prompt": prompt, **kwargs})
        return AgentResponse(message="route_target: done")


def _build_checkpoint_registry() -> Registry:
    registry = Registry()
    registry.register_namespace("mtp", None)
    for toolset_name in ("fs", "job", "web", "tool"):
        registry.register_toolset("mtp", toolset_name, object)
    registry.register_namespace("aide", None)
    registry.register_toolset("aide", "checkpoint", object)
    registry.register_tool("aide", "checkpoint", "submit_checkpoint", lambda *args, **kwargs: "ok")
    registry.register_tool("aide", "checkpoint", "ask_human", lambda *args, **kwargs: "ok")
    registry.register_tool("aide", "checkpoint", "early_exit", lambda *args, **kwargs: "ok")
    registry.register_toolset("aide", "eval", object)
    registry.register_tool("aide", "eval", "evaluation", lambda *args, **kwargs: "ok")
    registry.register_toolset("aide", "trace", object)
    registry.register_tool("aide", "trace", "trace_summary", lambda *args, **kwargs: {})
    registry.register_tool("aide", "trace", "trace_evidence", lambda *args, **kwargs: {})
    registry.register_tool("aide", "trace", "trace_events", lambda *args, **kwargs: {})
    registry.register_tool("mtp", "fs", "read", lambda *args, **kwargs: "")
    registry.register_tool("mtp", "fs", "glob", lambda *args, **kwargs: "")
    registry.register_tool("mtp", "fs", "ripgrep", lambda *args, **kwargs: "")
    registry.register_tool("mtp", "fs", "write", lambda *args, **kwargs: "")
    registry.register_tool("mtp", "fs", "edit", lambda *args, **kwargs: "")
    registry.register_tool("mtp", "fs", "delete", lambda *args, **kwargs: "")
    registry.register_tool("mtp", "fs", "shell", lambda *args, **kwargs: "")
    registry.register_toolset("aide", "team", object)
    registry.register_tool("aide", "team", "team_create", lambda *args, **kwargs: "ok")
    registry.register_tool("aide", "team", "team_send", lambda *args, **kwargs: "ok")
    registry.register_tool("aide", "team", "team_read", lambda *args, **kwargs: "ok")
    registry.register_tool("aide", "team", "team_members", lambda *args, **kwargs: "ok")
    registry.register_tool("aide", "team", "team_discover", lambda *args, **kwargs: "ok")
    registry.register_toolset("aide", "handoff", object)
    registry.register_tool("aide", "handoff", "handoff", lambda *args, **kwargs: "ok")
    registry.register_toolset("aide", "channel", object)
    registry.register_tool("aide", "channel", "reply", lambda *args, **kwargs: "ok")
    registry.register_tool("aide", "channel", "send_message", lambda *args, **kwargs: "ok")
    return registry


def _build_graph() -> tuple[SubGraph, Node]:
    action_node = Node(
        id="step",
        type=NodeType.ACTION,
        name="Step",
        prompt="Take a step",
        edges=[Edge(to="done", condition="finished")],
    )
    graph = SubGraph(
        name="demo",
        description="tool filter test",
        nodes=[
            Node(
                id="sense",
                type=NodeType.INTENTION,
                name="Sense",
                prompt="sense",
                edges=[Edge(to="step", condition="ready")],
            ),
            action_node,
            Node(
                id="done",
                type=NodeType.RESULT,
                name="Done",
                prompt="done",
                edges=[],
            ),
        ],
    )
    return graph, action_node


def test_registry_without_tools_removes_specified_tools() -> None:
    """Utility function test: registry_without_tools removes specified entries."""
    registry = Registry()
    registry.register_namespace("ns", None)
    registry.register_toolset("ns", "ts", object)
    registry.register_tool("ns", "ts", "keep_me", lambda: "ok")
    registry.register_tool("ns", "ts", "remove_me", lambda: "ok")

    filtered = tool_registrar.registry_without_tools(
        registry,
        {"ns": {"ts": ["remove_me"]}},
    )

    assert filtered is not None
    toolset = filtered.get_toolset("ns", "ts")
    assert toolset is not None
    assert "keep_me" in toolset.tools
    assert "remove_me" not in toolset.tools


def test_supervisor_tool_policy_merges_task_and_node_hidden_tools() -> None:
    deps = SupervisorDeps(
        oracle=OracleFunction(_FakeExecutor()),
        compiler=PromptCompiler(),
        event_bus=EventBus(),
        registry=_build_checkpoint_registry(),
        tool_policy=ToolPolicy(hidden_builtins={"optional_tool"}),
    )
    node = Node(id="a", type=NodeType.ACTION, name="Act", prompt="act", edges=[])

    policy = deps._effective_tool_policy_for_node(node, evaluate_mode="hitl")

    assert policy.hidden_builtins == {"optional_tool", "evaluation"}


def test_prune_instance_tools_removes_policy_builtins_from_shell() -> None:
    from mtp.runtime import Instance

    instance = Instance()
    instance.builtins["optional_tool"] = lambda: None
    instance._shell.user_ns["optional_tool"] = object()

    SupervisorDeps._prune_instance_tools(instance, {"optional_tool"})

    assert "optional_tool" not in instance.builtins
    assert "optional_tool" not in instance._shell.user_ns


def test_action_node_gets_all_tools() -> None:
    """ACTION nodes get all registered tools (no filtering)."""
    registry = _build_checkpoint_registry()
    graph, action_node = _build_graph()
    deps = SupervisorDeps(
        oracle=OracleFunction(_FakeExecutor()),
        compiler=PromptCompiler(),
        event_bus=EventBus(),
        registry=registry,
    )
    context = IntentContext(user_intent="test")

    action_runtime = deps.build_model(context, action_node, graph)
    builtins = action_runtime.instance.builtins
    assert "submit_checkpoint" in builtins
    assert "trace_summary" in builtins
    assert "trace_evidence" in builtins
    assert "trace_events" in builtins
    assert "write" in builtins
    assert "team_create" in builtins
    assert "team_send" in builtins
    assert "handoff" in builtins
    assert "reply" in builtins
    assert "send_message" in builtins
    assert "submit_report" not in builtins


def test_intention_node_has_read_only_non_communication_surface() -> None:
    registry = _build_checkpoint_registry()
    graph, _action_node = _build_graph()
    intention_node = graph.get_node_by_id("sense")
    assert intention_node is not None
    deps = SupervisorDeps(
        oracle=OracleFunction(_FakeExecutor()),
        compiler=PromptCompiler(),
        event_bus=EventBus(),
        registry=registry,
    )
    context = IntentContext(user_intent="test")

    runtime = deps.build_model(context, intention_node, graph)
    builtins = runtime.instance.builtins
    assert runtime.registry is not None
    assert runtime.registry.get_toolset("aide", "handoff") is None
    team_tools = runtime.registry.get_toolset("aide", "team")
    assert team_tools is not None
    assert set(team_tools.tools) == {"team_read", "team_members", "team_discover"}

    assert "read" in builtins
    assert "ripgrep" in builtins
    assert "team_read" in builtins
    assert "submit_checkpoint" not in builtins
    assert "ask_human" not in builtins
    assert "team_create" not in builtins
    assert "team_send" not in builtins
    assert "handoff" not in builtins
    assert "reply" not in builtins
    assert "send_message" not in builtins
    assert "write" not in builtins
    assert "shell" not in builtins


def test_result_node_cannot_reuse_action_side_effect_tools_from_shared_instance() -> None:
    registry = _build_checkpoint_registry()
    graph, action_node = _build_graph()
    result_node = graph.get_node_by_id("done")
    assert result_node is not None
    deps = SupervisorDeps(
        oracle=OracleFunction(_FakeExecutor()),
        compiler=PromptCompiler(),
        event_bus=EventBus(),
        registry=registry,
    )
    context = IntentContext(user_intent="test")

    action_runtime = deps.build_model(context, action_node, graph)
    assert "handoff" in action_runtime.instance.builtins
    assert "team_send" in action_runtime.instance.builtins

    result_runtime = deps.build_model(context, result_node, graph)
    builtins = result_runtime.instance.builtins

    assert "read" in builtins
    assert "team_read" in builtins
    assert "submit_checkpoint" not in builtins
    assert "ask_human" not in builtins
    assert "team_create" not in builtins
    assert "team_send" not in builtins
    assert "handoff" not in builtins
    assert "reply" not in builtins
    assert "send_message" not in builtins
    assert "write" not in builtins
    assert "shell" not in builtins


def test_evaluation_node_gets_audit_tools_and_read_only_fs() -> None:
    """EVALUATION nodes get eval feedback, trace audit, and read-only fs tools."""
    registry = _build_checkpoint_registry()
    graph, action_node = _build_graph()
    deps = SupervisorDeps(
        oracle=OracleFunction(_FakeExecutor()),
        compiler=PromptCompiler(),
        event_bus=EventBus(),
        registry=registry,
    )
    context = IntentContext(user_intent="test")

    eval_runtime = deps.build_evaluation_model(context, action_node, graph)
    builtins = eval_runtime.instance.builtins
    assert "evaluation" in builtins
    assert "submit_checkpoint" not in builtins
    assert "ask_human" not in builtins
    assert "trace_summary" in builtins
    assert "trace_evidence" in builtins
    assert "trace_events" in builtins
    assert "read" in builtins
    assert "glob" in builtins
    assert "ripgrep" in builtins
    assert "early_exit" not in builtins
    assert "write" not in builtins
    assert "edit" not in builtins
    assert "delete" not in builtins
    assert "shell" not in builtins
    assert "tool_search" not in builtins
    assert "submit_report" not in builtins


def test_default_tool_filter_for_evaluation_allows_trace_and_read_only_fs() -> None:
    """EVALUATION node type gets eval feedback, trace, and read-only fs."""
    node = Node(id="e", type=NodeType.EVALUATION, name="Eval", prompt="eval", edges=[])
    assert tool_registrar.default_tool_filter_for_node(node) == {
        "mtp": {
            "fs": ["read", "glob", "ripgrep"],
        },
        "aide": {
            "eval": ["evaluation"],
            "trace": ["trace_summary", "trace_evidence", "trace_events"],
        },
    }


def test_default_tool_filter_for_intention_is_read_only() -> None:
    node = Node(id="i", type=NodeType.INTENTION, name="Intend", prompt="intent", edges=[])

    assert tool_registrar.default_tool_filter_for_node(node) == {
        "mtp": {
            "fs": ["read", "glob", "ripgrep"],
        },
        "aide": {
            "memory": ["memory_search", "memory_get"],
            "team": ["team_read", "team_members", "team_discover"],
            "trace": ["trace_summary", "trace_evidence", "trace_events"],
        },
    }


def test_default_tool_filter_for_action_is_none() -> None:
    """ACTION node type gets None filter (all tools available)."""
    node = Node(id="a", type=NodeType.ACTION, name="Act", prompt="act", edges=[])
    assert tool_registrar.default_tool_filter_for_node(node) is None


@pytest.mark.asyncio
async def test_dialectics_disables_tools_at_oracle_boundary() -> None:
    executor = _CaptureExecutor()
    oracle = OracleFunction(executor)

    await oracle.dialectics(
        user_prompt="review and route",
        deps=None,
        eval_valid_targets=["done"],
    )

    assert executor.calls
    assert executor.calls[0]["allow_tools"] is False
