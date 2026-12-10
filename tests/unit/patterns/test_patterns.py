"""Tests for PatternLoader and pattern integration."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

from intent_claw.models.execution import PatternDefaultEvaluateConfig
from intent_claw.paths import RESOURCES_DIR
from intent_claw.models.workspace import PatternEntry
from intent_claw.models.execution import PatternExecutionSpec
from intent_claw.patterns.executor import PatternExecutor
from intent_claw.patterns.loader import PatternLoader
from intent_core import GraphRunner, IntentInput, PatternParser
from intent_core.executor.base import Executor
from intent_core.models.agent import AgentResponse
from intent_core.runtime.event import EventBus
from intent_core.tracing.record import Recorder
from intent_core.tracing.tracer import Tracer
from intent_core.prompting import PromptCompileContext

# Count default patterns shipped in resources/patterns/
_DEFAULT_PATTERN_COUNT = len(list((RESOURCES_DIR / "patterns").glob("*.y*ml")))


# ── PatternLoader ────────────────────────────────────────────────────

class TestPatternLoader:
    def _write_pattern(self, patterns_dir: Path, filename: str, content: str) -> None:
        patterns_dir.mkdir(parents=True, exist_ok=True)
        (patterns_dir / filename).write_text(content, encoding="utf-8")

    def test_discover_single_yaml(self, tmp_path):
        self._write_pattern(
            tmp_path / "patterns", "hello.yaml",
            "name: hello\ndescription: Simple greeting\nnodes: []\n",
        )
        loader = PatternLoader(tmp_path)
        loader.discover()

        assert "hello" in loader.patterns
        p = loader.patterns["hello"]
        assert p.name == "hello"
        assert p.description == "Simple greeting"

    def test_discover_yml_extension(self, tmp_path):
        self._write_pattern(
            tmp_path / "patterns", "report.yml",
            "name: report\ndescription: Generate report\n",
        )
        loader = PatternLoader(tmp_path)
        loader.discover()
        assert "report" in loader.patterns

    def test_discover_multiple(self, tmp_path):
        self._write_pattern(tmp_path / "patterns", "a.yaml", "name: a\ndescription: A\n")
        self._write_pattern(tmp_path / "patterns", "b.yml", "name: b\ndescription: B\n")
        loader = PatternLoader(tmp_path)
        loader.discover()
        assert "a" in loader.patterns
        assert "b" in loader.patterns
        assert len(loader.patterns) == _DEFAULT_PATTERN_COUNT + 2

    def test_name_falls_back_to_stem(self, tmp_path):
        self._write_pattern(
            tmp_path / "patterns", "fallback.yaml",
            "description: no name field\n",
        )
        loader = PatternLoader(tmp_path)
        loader.discover()
        assert "fallback" in loader.patterns

    def test_list_patterns(self, tmp_path):
        self._write_pattern(tmp_path / "patterns", "x.yaml", "name: x\ndescription: X\n")
        loader = PatternLoader(tmp_path)
        loader.discover()
        result = loader.list_patterns()
        assert len(result) == _DEFAULT_PATTERN_COUNT + 1
        assert all(isinstance(r, PatternEntry) for r in result)

    def test_get_existing(self, tmp_path):
        self._write_pattern(tmp_path / "patterns", "p.yaml", "name: p\ndescription: P\n")
        loader = PatternLoader(tmp_path)
        loader.discover()
        assert loader.get("p") is not None
        assert loader.get("p").name == "p"

    def test_get_missing(self, tmp_path):
        loader = PatternLoader(tmp_path)
        loader.discover()
        assert loader.get("nope") is None

    def test_get_summary_xml(self, tmp_path):
        self._write_pattern(tmp_path / "patterns", "r.yaml", "name: report\ndescription: Daily report\n")
        loader = PatternLoader(tmp_path)
        loader.discover()
        xml = loader.get_summary_xml()
        assert 'name="report"' in xml
        assert 'description="Daily report"' in xml

    def test_ignores_non_yaml_files(self, tmp_path):
        pdir = tmp_path / "patterns"
        pdir.mkdir(parents=True)
        (pdir / "readme.md").write_text("not a pattern", encoding="utf-8")
        (pdir / "data.json").write_text("{}", encoding="utf-8")
        loader = PatternLoader(tmp_path)
        loader.discover()
        # Only default patterns, no extra from non-yaml files
        assert len(loader.patterns) == _DEFAULT_PATTERN_COUNT

    def test_skips_invalid_yaml(self, tmp_path):
        self._write_pattern(tmp_path / "patterns", "bad.yaml", ":\n  - :\n  [invalid")
        loader = PatternLoader(tmp_path)
        loader.discover()
        # Only default patterns, invalid yaml skipped
        assert len(loader.patterns) == _DEFAULT_PATTERN_COUNT

    def test_rediscover_clears(self, tmp_path):
        self._write_pattern(tmp_path / "patterns", "a.yaml", "name: a\ndescription: A\n")
        loader = PatternLoader(tmp_path)
        loader.discover()
        assert "a" in loader.patterns
        assert len(loader.patterns) == _DEFAULT_PATTERN_COUNT + 1

        (tmp_path / "patterns" / "a.yaml").unlink()
        loader.discover()
        assert "a" not in loader.patterns
        assert len(loader.patterns) == _DEFAULT_PATTERN_COUNT

    def test_discover_with_builtin_patterns(self, tmp_path):
        loader = PatternLoader(tmp_path)
        loader.discover()

        assert "ralphloop" in loader.patterns
        p = loader.patterns["ralphloop"]
        assert p.name == "ralphloop"
        assert p.path.name == "ralphloop.yaml"

    def test_builtin_debate_pattern_parses(self):
        graph = PatternParser.parse_file(RESOURCES_DIR / "patterns" / "debate.yaml")

        assert graph.name == "debate"
        assert graph.entry_node.id == "run_debate"
        assert len(graph.nodes) == 1
        assert graph.nodes[0].type == "intention"
        assert "participant_node_id" in graph.nodes[0].prompt
        assert "Do not create a new pro/con/analyst node per round" in graph.nodes[0].prompt
        assert "natural-language topic" in graph.nodes[0].prompt
        assert "Do not ask the user to manually create or pass a space_id" in graph.nodes[0].prompt
        assert "per-run nonce/uuid" in graph.nodes[0].prompt
        assert "Do not use only the topic hash" in graph.nodes[0].prompt
        assert "do not pass" in graph.nodes[0].prompt
        assert "join_mode" in graph.nodes[0].prompt

    def test_builtin_debate_worker_pattern_parses(self):
        graph = PatternParser.parse_file(RESOURCES_DIR / "patterns" / "debate_worker.yaml")

        assert graph.name == "debate_worker"
        assert graph.entry_node.id == "write_claim"
        assert len(graph.nodes) == 1
        assert "participant_node_id" in graph.nodes[0].prompt
        assert "do not register a fresh debate-pro" in graph.nodes[0].prompt

    def test_workspace_pattern_overrides_builtin(self, tmp_path):
        self._write_pattern(
            tmp_path / "patterns",
            "ralphloop.yaml",
            "name: ralphloop\ndescription: workspace override\nnodes: []\n",
        )
        loader = PatternLoader(tmp_path)
        loader.discover()

        p = loader.patterns["ralphloop"]
        assert p.description == "workspace override"
        assert p.path == tmp_path / "patterns" / "ralphloop.yaml"

    def test_pattern_default_evaluate_supports_prompt_and_skill(self, tmp_path):
        self._write_pattern(
            tmp_path / "patterns",
            "review.yaml",
            "\n".join(
                [
                    "name: review",
                    "description: review pattern",
                    "default_evaluate:",
                    "  mode: autoapprove",
                    "  prompt: quality",
                    "  skill: reviewer",
                    "  resources:",
                    "    - prompt:completeness",
                    "nodes: []",
                    "",
                ]
            ),
        )
        loader = PatternLoader(tmp_path)
        loader.discover()

        pattern = loader.get("review")
        assert pattern is not None
        assert pattern.default_evaluate.mode == "autoapprove"
        assert pattern.default_evaluate.resource_refs() == [
            "prompt:completeness",
            "prompt:quality",
            "skill:reviewer",
        ]

    def test_explore_plan_execute_prompt_includes_prr_checkpoints(self):
        pattern_path = RESOURCES_DIR / "patterns" / "explore_plan_execute.yaml"
        data = yaml.safe_load(pattern_path.read_text(encoding="utf-8"))
        nodes = {node["id"]: node for node in data["nodes"]}
        explore_edges = {edge["to"] for edge in nodes["explore"]["edge"]}
        explore_conditions = {edge["condition"] for edge in nodes["explore"]["edge"]}

        assert "approved plan already exists" in nodes["plan"]["prompt"]
        assert "review checkpoint before any real execution" in nodes["plan"]["prompt"]
        assert "next_gate" in nodes["plan"]["prompt"]
        assert "execute_step" in explore_edges
        assert "done" in explore_edges
        assert "approved plan already exists and execution should continue" in explore_conditions
        assert "approved review already exists and final report should be generated" in explore_conditions
        assert "Produce the final report" in nodes["done"]["prompt"]


@pytest.mark.asyncio
async def test_pattern_executor_prefers_message_over_empty_data(tmp_path):
    graph_path = tmp_path / "demo.yaml"
    graph_path.write_text(
        "\n".join(
            [
                "name: demo",
                "description: demo",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: start",
                "  edge:",
                "  - to: done",
                "    condition: next",
                "- id: done",
                "  type: result",
                "  name: Done",
                "  prompt: done",
                "",
            ]
        ),
        encoding="utf-8",
    )

    class _FakeGraphRunner:
        def __init__(self, *args, **kwargs) -> None:
            self.runtime_context = MagicMock(instance=None)

        async def execute(self, initial_params):
            return AgentResponse(
                message="final summary",
                data={},
                raw_response='{"message":"final summary","data":{}}',
                usage={},
            )

    executor = PatternExecutor(name="demo", graph_path=graph_path)
    with patch("intent_core.GraphRunner", _FakeGraphRunner):
        result = await executor.execute("do work", executor=MagicMock())

    assert result.message == "final summary"


@pytest.mark.asyncio
async def test_pattern_executor_uses_pattern_default_evaluate_resources(tmp_path):
    graph_path = tmp_path / "demo.yaml"
    graph_path.write_text(
        "\n".join(
            [
                "name: demo",
                "description: demo",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: start",
                "  edge:",
                "  - to: act",
                "    condition: next",
                "- id: act",
                "  type: action",
                "  name: Act",
                "  prompt: act",
                "  edge:",
                "  - to: done",
                "    condition: next",
                "- id: done",
                "  type: result",
                "  name: Done",
                "  prompt: done",
                "",
            ]
        ),
        encoding="utf-8",
    )
    prompts_dir = tmp_path / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (prompts_dir / "quality.md").write_text("Check completeness", encoding="utf-8")
    skill_dir = tmp_path / "skills" / "reviewer"
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: reviewer\ndescription: reviewer\n---\nCheck security impact\n",
        encoding="utf-8",
    )

    captured_kwargs: dict[str, object] = {}

    class _FakeGraphRunner:
        def __init__(self, *args, **kwargs) -> None:
            captured_kwargs.update(kwargs)
            self.runtime_context = MagicMock(instance=None)

        async def execute(self, initial_params):
            return AgentResponse(
                message="done",
                data={},
                raw_response='{"message":"done"}',
                usage={},
            )

    executor = PatternExecutor(
        name="demo",
        graph_path=graph_path,
        default_evaluate=PatternDefaultEvaluateConfig(
            mode="autoapprove",
            prompts=["quality"],
            skills=["reviewer"],
        ),
    )
    with patch("intent_core.GraphRunner", _FakeGraphRunner):
        result = await executor.execute(
            "do work",
            executor=MagicMock(),
            workspace_path=tmp_path,
            resource_root=tmp_path,
        )

    assert result.message == "done"
    # Evaluate config is now in graph.metadata (not request_metadata)
    graph = captured_kwargs["graph"]
    assert graph.metadata["evaluate_modes"] == {"act": "autoapprove"}
    assert "[Prompt Resource: quality]\nCheck completeness" in graph.metadata["evaluate_criteria"]["act"]
    assert "[Skill Resource: reviewer]\nCheck security impact" in graph.metadata["evaluate_criteria"]["act"]


@pytest.mark.asyncio
async def test_pattern_executor_clamps_max_steps_to_minimum_completion_path(tmp_path):
    graph_path = tmp_path / "demo.yaml"
    graph_path.write_text(
        "\n".join(
            [
                "name: demo",
                "description: demo",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: start",
                "  edge:",
                "  - to: plan",
                "    condition: ready",
                "- id: plan",
                "  type: action",
                "  name: Plan",
                "  prompt: plan",
                "  edge:",
                "  - to: check",
                "    condition: planned",
                "- id: check",
                "  type: evaluation",
                "  name: Check",
                "  prompt: check",
                "  edge:",
                "  - to: done",
                "    condition: done",
                "  - to: plan",
                "    condition: retry",
                "- id: done",
                "  type: result",
                "  name: Done",
                "  prompt: done",
                "",
            ]
        ),
        encoding="utf-8",
    )

    executor = PatternExecutor(name="demo", graph_path=graph_path)
    from intent_core import PatternParser

    graph = PatternParser.parse_file(graph_path)
    overlaid = executor._apply_execution_overlay(
        graph,
        PatternExecutionSpec(max_steps=2),
    )

    assert overlaid.max_steps == 4


@pytest.mark.asyncio
async def test_pattern_executor_preserves_pattern_max_steps_floor(tmp_path):
    graph_path = tmp_path / "demo.yaml"
    graph_path.write_text(
        "\n".join(
            [
                "name: demo",
                "description: demo",
                "max_steps: 20",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: start",
                "  edge:",
                "  - to: done",
                "    condition: ready",
                "- id: done",
                "  type: result",
                "  name: Done",
                "  prompt: done",
                "",
            ]
        ),
        encoding="utf-8",
    )

    executor = PatternExecutor(name="demo", graph_path=graph_path)
    from intent_core import PatternParser

    graph = PatternParser.parse_file(graph_path)
    overlaid = executor._apply_execution_overlay(
        graph,
        PatternExecutionSpec(max_steps=2),
    )

    assert overlaid.max_steps == 20


@pytest.mark.asyncio
async def test_pattern_executor_keeps_non_empty_structured_data(tmp_path):
    graph_path = tmp_path / "demo.yaml"
    graph_path.write_text(
        "\n".join(
            [
                "name: demo",
                "description: demo",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: start",
                "  edge:",
                "  - to: done",
                "    condition: next",
                "- id: done",
                "  type: result",
                "  name: Done",
                "  prompt: done",
                "",
            ]
        ),
        encoding="utf-8",
    )

    class _FakeGraphRunner:
        def __init__(self, *args, **kwargs) -> None:
            self.runtime_context = MagicMock(instance=None)

        async def execute(self, initial_params):
            return AgentResponse(
                message="final summary",
                data={"status": "ok"},
                raw_response='{"message":"final summary","data":{"status":"ok"}}',
                usage={},
            )

    executor = PatternExecutor(name="demo", graph_path=graph_path)
    with patch("intent_core.GraphRunner", _FakeGraphRunner):
        result = await executor.execute("do work", executor=MagicMock())

    assert result.message == "final summary"


def test_recorder_uses_workspace_sessions_dir_when_base_dir_is_provided(tmp_path):
    sessions_dir = tmp_path / ".aide" / "sessions"
    recorder = Recorder(
        graph_name="ralphloop",
        base_dir=sessions_dir,
        session_id="task:demo",
    )

    assert recorder.context_file is not None
    assert recorder.context_file == sessions_dir / "task_demo.jsonl"


def test_tracer_reads_canonical_workspace_trace_files(tmp_path):
    sessions_dir = tmp_path / ".aide" / "sessions"
    sessions_dir.mkdir(parents=True, exist_ok=True)
    flat_file = sessions_dir / "task_demo.jsonl"
    flat_file.write_text(
        "\n".join(
            [
                '{"_type":"metadata","id":"task:demo","created_at":"2026-03-31T12:00:00+00:00","task_id":"","trigger":"","report_title":"","report_content":"","report_type":""}',
                '{"_type":"event","event_type":"ExecutionStartEvent","session_id":"task:demo","timestamp":"2026-03-31T12:00:01+00:00","data":{"graph_name":"ralphloop","total_steps":2}}',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sessions_dir / "task_other.jsonl").write_text(
        '{"_type":"event","event_type":"ExecutionStartEvent","session_id":"task:other","timestamp":"2026-03-31T12:00:02+00:00","data":{"graph_name":"other","total_steps":1}}\n',
        encoding="utf-8",
    )

    tracer = Tracer(graph_name="ralphloop", base_dir=sessions_dir)
    paths = [snapshot.path for snapshot in tracer.scan()]

    assert paths == [flat_file]


def test_intent_executor_uses_workspace_sessions_for_pattern_traces(tmp_path):
    graph_path = tmp_path / "demo.yaml"
    graph_path.write_text(
        "\n".join(
            [
                "name: ralphloop",
                "description: demo",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: start",
                "  edge:",
                "  - to: done",
                "    condition: next",
                "- id: done",
                "  type: result",
                "  name: Done",
                "  prompt: done",
                "",
            ]
        ),
        encoding="utf-8",
    )
    graph = PatternParser.parse_file(graph_path)
    workspace_path = tmp_path / ".aide"
    executor = GraphRunner(graph=graph, agent=MagicMock(), workspace_path=workspace_path)

    assert executor.context_file is not None
    assert executor.context_file == workspace_path / "sessions" / f"{executor.recorder.session_id}.jsonl"
    assert executor.runtime_context.tracer is not None
    assert executor.runtime_context.tracer.base_dir == workspace_path / "sessions"
    assert executor.runtime_context.tracer.session_id == executor.recorder.session_id


@pytest.mark.asyncio
async def test_pattern_executor_prefers_error_over_empty_payload(tmp_path):
    graph_path = tmp_path / "demo.yaml"
    graph_path.write_text(
        "\n".join(
            [
                "name: demo",
                "description: demo",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: start",
                "  edge:",
                "  - to: done",
                "    condition: next",
                "- id: done",
                "  type: result",
                "  name: Done",
                "  prompt: done",
                "",
            ]
        ),
        encoding="utf-8",
    )

    class _FakeGraphRunner:
        def __init__(self, *args, **kwargs) -> None:
            self.runtime_context = MagicMock(instance=None)

        async def execute(self, initial_params):
            return AgentResponse(
                data={},
                error="pattern failed upstream",
                raw_response="{}",
                usage={},
            )

    executor = PatternExecutor(name="demo", graph_path=graph_path)
    with patch("intent_core.GraphRunner", _FakeGraphRunner):
        result = await executor.execute("do work", executor=MagicMock())

    assert result.error == "pattern failed upstream"


@pytest.mark.asyncio
async def test_result_node_executes_and_returns_its_own_output(tmp_path):
    from intent_core.models.eval_state import EvalReasoned
    from intent_core.models.agent import TitleSummary
    from intent_core.runtime.nodes import EvalNode

    graph_path = tmp_path / "demo.yaml"
    graph_path.write_text(
        "\n".join(
            [
                "name: demo",
                "description: demo",
                "nodes:",
                "- id: start",
                "  type: intention",
                "  name: Start",
                "  prompt: start",
                "  edge:",
                "  - to: build",
                "    condition: ready",
                "- id: build",
                "  type: action",
                "  name: Build",
                "  prompt: build",
                "  edge:",
                "  - to: done",
                "    condition: built",
                "- id: done",
                "  type: result",
                "  name: Done",
                "  prompt: done",
                "",
            ]
        ),
        encoding="utf-8",
    )

    class _SequentialExecutor(Executor):
        def __init__(self, responses, event_bus=None) -> None:
            super().__init__(model=None, event_bus=event_bus)
            self._responses = list(responses)

        async def run(self, prompt, *, schema=None, **kwargs):
            if schema is TitleSummary:
                return AgentResponse(
                    data={"title": "Summary", "summary": "ok"},
                    raw_response='{"title":"Summary","summary":"ok"}',
                    usage={},
                )
            return self._responses.pop(0)

    graph = PatternParser.parse_file(graph_path)
    event_bus = EventBus()
    executor = _SequentialExecutor(
        [
            AgentResponse(data={"objective": "demo"}, raw_response='{"objective":"demo"}', usage={}),
            AgentResponse(data={"report": "compiled"}, raw_response='{"report":"compiled"}', usage={}),
            AgentResponse(data={"status": "DONE", "final": "compiled"}, raw_response='{"status":"DONE"}', usage={}),
        ],
        event_bus=event_bus,
    )
    intent_executor = GraphRunner(graph=graph, agent=executor, event_bus=event_bus)

    async def _approve(*args, **kwargs) -> AgentResponse:
        return AgentResponse(data=EvalReasoned(), message="", raw_response="", usage={})

    with patch.object(EvalNode, "_ai_evaluate", _approve):
        result = await intent_executor.execute(IntentInput(user_intent="do work"))

    # RESULT nodes now always execute — result.data reflects the done node's
    # own output rather than passing through the previous action's data.
    assert result.data == {"status": "DONE", "final": "compiled"}

