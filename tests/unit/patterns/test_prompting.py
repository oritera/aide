"""Tests for the shared composable prompt compiler."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from intent_core.config.manager import AideConfig
from intent_core.models.edge import Edge
from intent_core.models.graph import SubGraph
from intent_core.models.intent import IntentInput
from intent_core.models.node import Node, NodeType
from intent_core.prompting import (
    PromptCompileContext,
    PromptCompiler,
    PromptSection,
    RuntimeToolContract,
)
from intent_core.runtime.compiler import create_node_compiler
from intent_core.runtime.context import IntentContext
from intent_core.runtime.executor import GraphRunner
from intent_core.runtime.system_prompt import runtime_context_text
from intent_core.models.agent import AgentResponse
from intent_claw.agent.context import ContextBuilder
from intent_claw.patterns.loader import PatternLoader
from intent_claw.agent.sections import ResourceSection
from intent_claw.agent.resources import create_prompt_loader, managed_prompt_names
from intent_claw.context import RequestContext, _current_request
from intent_claw.memory.loader import MemoryLoader
from intent_claw.memory.markdown import MarkdownMemory
from intent_claw.models.session import Session
from intent_claw.tools.context import WorkspaceContext
from mtp.runtime import Instance


from pydantic import PrivateAttr


class _StaticSection(PromptSection):
    _text: str = PrivateAttr(default="")

    def __init__(self, *, text: str = "", **data):
        super().__init__(**data)
        self._text = text

    async def build(self, ctx: PromptCompileContext) -> str:
        return self._text


class _AsyncSection(PromptSection):
    name: str = "async"
    priority: int = 20

    async def build(self, ctx: PromptCompileContext) -> str:
        return "from async"


class _SyncSection(PromptSection):
    name: str = "sync"
    priority: int = 15

    def build(self, ctx: PromptCompileContext) -> str:
        return "from sync"


@pytest.mark.asyncio
async def test_resource_section_injects_task_md_for_node_prompts() -> None:
    graph = SubGraph(
        name="demo",
        description="demo",
        nodes=[
            Node(
                id="start",
                type=NodeType.INTENTION,
                name="Start",
                prompt="start",
                edges=[Edge(to="run", condition="start")],
            ),
            Node(id="run", type=NodeType.ACTION, name="Run", prompt="run"),
            Node(id="done", type=NodeType.RESULT, name="Done", prompt="done"),
        ],
        metadata={"task_md": "Call handoff exactly once."},
    )

    action_text = await ResourceSection().build(
        PromptCompileContext(
            mode="user",
            node=graph.get_node_by_id("run"),
            graph=graph,
        ),
    )
    result_text = await ResourceSection().build(
        PromptCompileContext(
            mode="user",
            node=graph.get_node_by_id("done"),
            graph=graph,
        ),
    )
    intention_text = await ResourceSection().build(
        PromptCompileContext(
            mode="user",
            node=graph.get_node_by_id("start"),
            graph=graph,
        ),
    )

    assert "Call handoff exactly once." in action_text
    assert "Call handoff exactly once." not in intention_text
    assert "Call handoff exactly once." in result_text


@pytest.mark.asyncio
async def test_prompt_compiler_merges_sections() -> None:
    compiler = PromptCompiler(sections=[
        _StaticSection(name="identity", priority=10, text="alpha"),
        _StaticSection(name="shared", priority=20, text="first"),
        _StaticSection(name="replace-me", priority=30, text="older"),
        _StaticSection(name="shared", priority=20, text="second"),
        _StaticSection(name="replace-me", priority=40, merge_mode="replace", text="newer"),
    ])

    text = await compiler.compile(PromptCompileContext(mode="system"))
    assert "# identity" in text
    assert "alpha" in text
    assert "first\n\nsecond" in text
    assert "older" not in text
    assert "newer" in text


@pytest.mark.asyncio
async def test_prompt_compiler_supports_async_sections() -> None:
    compiler = PromptCompiler(sections=[_AsyncSection()])

    text = await compiler.compile(PromptCompileContext(mode="system"))
    assert "# async" in text
    assert "from async" in text


@pytest.mark.asyncio
async def test_prompt_compiler_supports_mixed_sync_and_async_sections() -> None:
    compiler = PromptCompiler(sections=[_SyncSection(), _AsyncSection()])

    text = await compiler.compile(PromptCompileContext(mode="system"))
    assert "# sync" in text
    assert "from sync" in text
    assert "# async" in text
    assert "from async" in text


@pytest.mark.asyncio
async def test_context_builder_emits_markdown_system_prompt(tmp_path) -> None:
    memory = MarkdownMemory(tmp_path)
    memory.write_long_term("# Facts\n- prefers Python")
    builder = ContextBuilder(
        workspace=tmp_path,
        memory=memory,
        memory_loader=MemoryLoader(),
        config=AideConfig(claw={"workspace": str(tmp_path)}),
    )

    session = Session(id="cli:test")
    system_text = await builder.build_system_prompt(session, "python")
    context_text = await builder.build_context_prompt(session, "python")

    assert "# identity" in system_text
    assert "intent-claw agent" in system_text
    assert "# memory" in context_text
    assert "Workspace Memory" in context_text
    assert "prefers Python" in context_text


@pytest.mark.asyncio
async def test_context_builder_compiles_system_prompt_with_identity(tmp_path) -> None:
    builder = ContextBuilder(
        workspace=tmp_path,
        memory=MarkdownMemory(tmp_path),
        memory_loader=MemoryLoader(),
        config=AideConfig(claw={"workspace": str(tmp_path)}),
    )

    text = await builder.build_system_prompt(Session(id="cli:test"), "hello world")

    assert "# environment" in text


@pytest.mark.asyncio
async def test_context_builder_omits_patterns_from_system_prompt_even_when_loader_has_patterns(tmp_path) -> None:
    (tmp_path / "patterns").mkdir()
    (tmp_path / "patterns" / "probe.yaml").write_text(
        "name: probe\ndescription: prompt probe\nnodes: []\n",
        encoding="utf-8",
    )
    loader = PatternLoader(tmp_path)
    loader.discover()

    builder = ContextBuilder(
        workspace=tmp_path,
        memory=MarkdownMemory(tmp_path),
        memory_loader=MemoryLoader(),
        config=AideConfig(claw={"workspace": str(tmp_path)}),
    )

    text = await builder.build_system_prompt(Session(id="cli:test"), "hello world")

    assert "# patterns" not in text
    assert "Available Patterns" not in text


@pytest.mark.asyncio
async def test_context_builder_includes_checkpoint_context(tmp_path) -> None:
    from intent_claw.models.checkpoint import Checkpoint

    builder = ContextBuilder(
        workspace=tmp_path,
        memory=MarkdownMemory(tmp_path),
        memory_loader=MemoryLoader(),
        config=AideConfig(claw={"workspace": str(tmp_path)}),
    )
    session = Session(
        id="api:prr-demo",
        checkpoints=[
            Checkpoint(
                kind="plan",
                title="Passive PRR Plan",
                content="1. Identify targets\n2. Run passive flow\n3. Submit review",
                entity_id="hitl:test:plan:plan:1",
            ),
        ],
    )

    text = await builder.build_system_prompt(session, "approve")

    assert "# intent-state" in text
    assert "Passive PRR Plan" in text
    assert "Identify targets" in text
    # No feedback yet → rendered as awaiting review
    assert "awaiting review" in text


@pytest.mark.asyncio
async def test_context_builder_renders_multiple_checkpoints(tmp_path) -> None:
    from intent_claw.models.checkpoint import Checkpoint

    builder = ContextBuilder(
        workspace=tmp_path,
        memory=MarkdownMemory(tmp_path),
        memory_loader=MemoryLoader(),
        config=AideConfig(claw={"workspace": str(tmp_path)}),
    )
    session = Session(
        id="api:prr-demo",
        checkpoints=[
            Checkpoint(
                kind="plan",
                title="Option A",
                content="Sum 4+5=9",
                entity_id="hitl:test:plan:plan:1",
                human_feedback="choose A",
            ),
            Checkpoint(
                kind="plan",
                title="Option B",
                content="Product 4*5=20",
                entity_id="hitl:test:plan:plan:2",
                human_feedback="choose B",
            ),
        ],
    )

    text = await builder.build_system_prompt(session, "approve")

    # Both checkpoints plus their respective feedback must appear.
    assert "Option A" in text
    assert "Option B" in text
    assert "Sum 4+5=9" in text
    assert "Product 4*5=20" in text
    assert "choose A" in text
    assert "choose B" in text


@pytest.mark.asyncio
async def test_context_builder_puts_binding_context_facts_in_user_prompt(tmp_path) -> None:
    memory = MarkdownMemory(tmp_path)
    builder = ContextBuilder(
        workspace=tmp_path,
        memory=memory,
        memory_loader=MemoryLoader(),
        config=AideConfig(claw={"workspace": str(tmp_path)}),
    )

    manager = MagicMock()
    manager.find_workspace_by_binding.return_value = None

    ctx_token = _current_request.set(RequestContext(
        channel="dingtalk",
        session_id="group-123",
        metadata={
            "platform": "dingtalk",
            "is_group": True,
            "sender_id": "user-1",
            "conversation_id": "group-123",
            "context_scope": "shared",
            "binding_required": True,
        },
    ))
    ws_token = WorkspaceContext.model_construct(
        workspace=tmp_path,
        workspace_manager=manager,
    ).apply()
    try:
        system_text = await builder.build_system_prompt(Session(id="dingtalk:group-123"), "你好")
    finally:
        WorkspaceContext.restore(ws_token)
        _current_request.reset(ctx_token)

    assert "# environment" in system_text
    assert "source_channel: `dingtalk`" in system_text
    assert "# runtime_context" not in system_text
    assert "# ingress_policy" not in system_text


@pytest.mark.asyncio
async def test_context_builder_loads_managed_prompt_assets_from_resource_root(tmp_path) -> None:
    memory = MarkdownMemory(tmp_path)
    resource_root = tmp_path / "global_workspace"
    prompt_root = resource_root / "prompts"
    prompt_root.mkdir(parents=True)
    (prompt_root / "identity_claw.md").write_text("Managed identity prompt", encoding="utf-8")

    builder = ContextBuilder(
        workspace=tmp_path,
        memory=memory,
        memory_loader=MemoryLoader(),
        config=AideConfig(claw={"workspace": str(tmp_path)}),
        resource_root=resource_root,
    )

    text = await builder.build_system_prompt(Session(id="cli:test"), "python")

    assert "Managed identity prompt" in text


@pytest.mark.asyncio
async def test_context_builder_prefers_workspace_prompt_over_managed_prompt(tmp_path) -> None:
    memory = MarkdownMemory(tmp_path)
    config_root = tmp_path / ".aide"
    (config_root / "prompts").mkdir(parents=True)
    (config_root / "prompts" / "identity_claw.md").write_text("Local identity prompt", encoding="utf-8")

    resource_root = tmp_path / "global_workspace"
    prompt_root = resource_root / "prompts"
    prompt_root.mkdir(parents=True)
    (prompt_root / "identity_claw.md").write_text("Managed identity prompt", encoding="utf-8")

    builder = ContextBuilder(
        workspace=tmp_path,
        config_root=config_root,
        memory=memory,
        memory_loader=MemoryLoader(),
        config=AideConfig(claw={"workspace": str(tmp_path)}),
        resource_root=resource_root,
    )

    text = await builder.build_system_prompt(Session(id="cli:test"), "python")

    assert "Local identity prompt" in text
    assert "Managed identity prompt" not in text


def test_render_prompt_prefers_config_root_then_managed_resource_root(tmp_path) -> None:
    config_root = tmp_path / ".aide"
    resource_root = tmp_path / "global_workspace"
    (config_root / "prompts").mkdir(parents=True)
    (resource_root / "prompts").mkdir(parents=True)
    (resource_root / "prompts" / "workspace_identity.md").write_text(
        "Managed workspace prompt for {{ workspace_name }}",
        encoding="utf-8",
    )
    (config_root / "prompts" / "workspace_identity.md").write_text(
        "Local workspace prompt for {{ workspace_name }}",
        encoding="utf-8",
    )

    loader = create_prompt_loader(config_root=config_root, resource_root=resource_root)
    text = loader.render("workspace_identity", workspace_name="demo")

    assert text == "Local workspace prompt for demo"


def test_managed_prompt_names_are_explicit() -> None:
    assert managed_prompt_names() == [
        "hitl_ask_human",
        "identity_claw",
        "project_context",
        "subagent_guidance",
        "workspace_identity",
    ]


def test_intent_executor_preserves_injected_instance() -> None:
    graph = SubGraph(
        name="g",
        description="desc",
        nodes=[
            Node(
                id="start",
                type=NodeType.INTENTION,
                name="Start",
                prompt="do start",
                edges=[Edge(to_node="done", condition="always")],
            ),
            Node(
                id="done",
                type=NodeType.ACTION,
                name="Done",
                prompt="finish",
            ),
        ],
    )
    executor = GraphRunner(graph=graph, agent=MagicMock())
    injected = Instance(heap={"sentinel": True})
    executor.runtime_context.instance = injected

    state = executor._initialize_state(IntentInput(user_intent="hello", params={}))

    assert state.apg_context.instance is injected


def test_intent_context_uses_explicit_scoped_instance() -> None:
    ctx = IntentContext()
    original = Instance(heap={"old": True})
    scoped = Instance(heap={"new": True})
    ctx.instance = original

    selected = ctx.build_python_instance(scoped)

    assert selected is scoped
    assert ctx.instance is scoped


@pytest.mark.asyncio
async def test_prompt_compilers_use_unified_api() -> None:
    """All prompt types use the same PromptCompiler + PromptSection pattern."""
    # System prompt (direct section rendering)
    system_compiler = PromptCompiler(sections=[
        _StaticSection(name="role", priority=10, text="intent-claw agent"),
    ])
    system_prompt = await system_compiler.compile(PromptCompileContext(mode="system"))
    assert "# role" in system_prompt
    assert "intent-claw agent" in system_prompt

    # Node prompt
    node_compiler = create_node_compiler()
    node_ctx = IntentContext()
    node_prompt = await node_compiler.compile(
        PromptCompileContext(
            mode="user",
            node=Node(id="n1", name="Analyze", type=NodeType.ACTION, prompt="Do analysis"),
            edges=[],
            graph=None,
            intent_context=node_ctx,
        ),
    )
    assert "# node" in node_prompt
    assert "Analyze" in node_prompt


@pytest.mark.asyncio
async def test_action_prompt_renders_task_tool_signatures() -> None:
    node_compiler = create_node_compiler()
    prompt = await node_compiler.compile(
        PromptCompileContext(
            mode="user",
            node=Node(id="run", name="Run", type=NodeType.ACTION, prompt="do it"),
            task_tool_contracts=[
                RuntimeToolContract(
                    name="team_send",
                    signature="team_send(team: str, message: str) -> str",
                    description="Broadcast a message.",
                ),
            ],
        ),
    )

    assert "# task-tools" in prompt
    assert "Task-approved Python callables available inside `python_exec`" in prompt
    assert "they are not native model tools" in prompt
    assert "team_send(team: str, message: str) -> str" in prompt
    assert "Broadcast a message." in prompt


@pytest.mark.asyncio
async def test_result_prompt_renders_previous_action_result() -> None:
    node_compiler = create_node_compiler()
    prompt = await node_compiler.compile(
        PromptCompileContext(
            mode="user",
            node=Node(id="done", name="Done", type=NodeType.RESULT, prompt="finish"),
            previous_action_result=AgentResponse(
                data={
                    "attempt_summary": "sent team message",
                    "candidate_result": "TEAM_PROTOCOL_OK",
                },
            ),
        ),
    )

    assert "# previous-action-result" in prompt
    assert "TEAM_PROTOCOL_OK" in prompt


def test_runtime_context_text_omits_dynamic_time() -> None:
    text = runtime_context_text(cwd=Path("/tmp/workspace"))

    assert "Time:" not in text
    assert "OS:" in text
    assert "Python:" in text
    assert "CWD:" in text

