from __future__ import annotations

from pathlib import Path

import pytest


@pytest.mark.asyncio
async def test_node_prompt_keeps_task_md_for_non_entry_nodes() -> None:
    from intent_core.models.edge import Edge
    from intent_core.models.graph import SubGraph
    from intent_core.models.node import Node, NodeType
    from intent_core.runtime.compiler import create_node_compiler
    from intent_core.runtime.context import IntentContext
    from intent_core.prompting import PromptCompileContext
    from intent_claw.agent.sections import ResourceSection

    compiler = create_node_compiler(extra_sections=[ResourceSection()])
    graph = SubGraph(
        name="coverage",
        description="coverage",
        metadata={"task_md": "Call submit_review exactly once in run_action."},
        nodes=[
            Node(
                id="start",
                name="Start",
                type=NodeType.INTENTION,
                prompt="go",
                edges=[Edge(to_node="run_action", condition="always")],
            ),
            Node(
                id="run_action",
                name="Run Action",
                type=NodeType.ACTION,
                prompt="do it",
            ),
        ],
    )

    prompt = await compiler.compile(
        PromptCompileContext(
            mode="user",
            node=graph.nodes[1],
            edges=[],
            graph=graph,
            intent_context=IntentContext(),
        ),
    )

    assert "# node-resources" in prompt
    assert "Call submit_review exactly once in run_action." in prompt


@pytest.mark.asyncio
async def test_node_prompt_omits_task_md_for_entry_nodes() -> None:
    from intent_core.models.edge import Edge
    from intent_core.models.graph import SubGraph
    from intent_core.models.node import Node, NodeType
    from intent_core.runtime.compiler import create_node_compiler
    from intent_core.runtime.context import IntentContext
    from intent_core.prompting import PromptCompileContext
    from intent_claw.agent.sections import ResourceSection

    compiler = create_node_compiler(extra_sections=[ResourceSection()])
    graph = SubGraph(
        name="coverage",
        description="coverage",
        metadata={"task_md": "Entry nodes must see the task objective."},
        nodes=[
            Node(
                id="start",
                name="Start",
                type=NodeType.INTENTION,
                prompt="go",
                edges=[Edge(to_node="run_action", condition="always")],
            ),
            Node(
                id="run_action",
                name="Run Action",
                type=NodeType.ACTION,
                prompt="do it",
            ),
        ],
    )

    prompt = await compiler.compile(
        PromptCompileContext(
            mode="user",
            node=graph.nodes[0],
            edges=[],
            graph=graph,
            intent_context=IntentContext(),
        ),
    )

    assert "# node-resources" not in prompt
    assert "Entry nodes must see the task objective." not in prompt


@pytest.mark.asyncio
async def test_node_prompt_includes_bound_prompt_resources(tmp_path: Path) -> None:
    from intent_core.models.edge import Edge
    from intent_core.models.graph import SubGraph
    from intent_core.models.node import Node, NodeType
    from intent_core.runtime.compiler import create_node_compiler
    from intent_core.runtime.context import IntentContext
    from intent_core.prompting import PromptCompileContext
    from intent_claw.agent.resources import create_prompt_loader
    from intent_claw.agent.sections import ResourceSection

    config_root = tmp_path / ".aide"
    prompts_dir = config_root / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (prompts_dir / "project_context.md").write_text("Project context body", encoding="utf-8")
    (prompts_dir / "identity_claw.md").write_text("Identity prompt body", encoding="utf-8")

    compiler = create_node_compiler(extra_sections=[ResourceSection()])
    graph = SubGraph(
        name="coverage",
        description="coverage",
        metadata={
            "node_context": {
                "run_action": [
                    "prompt:project_context",
                    "prompt:identity_claw",
                ],
            },
        },
        nodes=[
            Node(
                id="start",
                name="Start",
                type=NodeType.INTENTION,
                prompt="go",
                edges=[Edge(to_node="run_action", condition="always")],
            ),
            Node(
                id="run_action",
                name="Run Action",
                type=NodeType.ACTION,
                prompt="do it",
            ),
        ],
    )

    prompt = await compiler.compile(
        PromptCompileContext(
            mode="user",
            node=graph.nodes[1],
            edges=[],
            graph=graph,
            intent_context=IntentContext(),
            config_root=config_root,
            prompt_loader=create_prompt_loader(config_root=config_root),
        ),
    )

    assert "# node-resources" in prompt
    assert "[Prompt Resource: project_context]\nProject context body" in prompt
    assert "[Prompt Resource: identity_claw]\nIdentity prompt body" in prompt


@pytest.mark.asyncio
async def test_node_prompt_renders_bound_prompt_templates_with_request_metadata(
    tmp_path: Path,
) -> None:
    from intent_core.models.graph import SubGraph
    from intent_core.models.node import Node, NodeType
    from intent_core.runtime.compiler import create_node_compiler
    from intent_core.runtime.context import IntentContext
    from intent_core.prompting import PromptCompileContext
    from intent_claw.agent.resources import create_prompt_loader
    from intent_claw.agent.types import ClawContext
    from intent_claw.agent.sections import ResourceSection

    config_root = tmp_path / ".aide"
    prompts_dir = config_root / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (prompts_dir / "project_context.md").write_text(
        "Current project: {{ project_id }}",
        encoding="utf-8",
    )

    compiler = create_node_compiler(extra_sections=[ResourceSection()])
    graph = SubGraph(
        name="coverage",
        description="coverage",
        metadata={
            "node_context": {
                "run_action": ["prompt:project_context"],
            },
        },
        nodes=[
            Node(
                id="start",
                name="Start",
                type=NodeType.INTENTION,
                prompt="go",
            ),
            Node(
                id="run_action",
                name="Run Action",
                type=NodeType.ACTION,
                prompt="do it",
            ),
        ],
    )

    prompt = await compiler.compile(
        PromptCompileContext(
            mode="user",
            node=graph.nodes[1],
            edges=[],
            graph=graph,
            intent_context=IntentContext(),
            config_root=config_root,
            prompt_loader=create_prompt_loader(config_root=config_root),
            claw=ClawContext(
                workspace_name="demo",
                request_metadata={"project_id": "project-123"},
            ),
        ),
    )

    assert "[Prompt Resource: project_context]\nCurrent project: project-123" in prompt

