"""Closed-loop tests for built-in ralphloop pattern."""

from __future__ import annotations

import re
from unittest.mock import patch

from intent_core.config.manager import AideConfig
from intent_core.executor.base import Executor
from intent_core.models.eval_state import EvalReasoned
from intent_core.models.agent import AgentResponse
from intent_core.runtime.nodes import EvalNode
from intent_claw.agent.loop import AgentLoop
from intent_claw.models.execution import ExecutionRequest


def _extract_node_name(prompt: str) -> str:
    match = re.search(r"(?m)^# node\s*\n\n([^\n]+)", prompt)
    if match:
        return match.group(1).strip()
    match = re.search(r"<node>\s*(.*?)(?:\n|$)", prompt)
    if match:
        return match.group(1).strip()
    match = re.search(r"<node>\s*(.*?)\s*</node>", prompt, flags=re.DOTALL)
    assert match is not None
    return match.group(1).strip()


class _LoopExecutor(Executor):
    def __init__(self) -> None:
        super().__init__(model=None, event_bus=None)
        self.nodes_seen: list[str] = []
        self.prompts_by_node: dict[str, str] = {}
        self.systems_by_node: dict[str, str] = {}
        self.schemas_seen: list[object] = []
        self.allow_tools_seen: list[tuple[str, bool]] = []
        self.action_runs = 0

    async def run(  # type: ignore[override]
        self,
        prompt: str,
        *,
        schema=None,
        system=None,
        deps=None,
        registry=None,
        allow_tools: bool = True,
        **kwargs,
    ) -> AgentResponse:
        self.schemas_seen.append(schema)
        node_name = _extract_node_name(prompt)
        self.nodes_seen.append(node_name)
        self.prompts_by_node[node_name] = prompt
        self.systems_by_node[node_name] = system or ""
        self.allow_tools_seen.append((node_name, allow_tools))

        if node_name == "RalphLoop Action":
            self.action_runs += 1
            return AgentResponse(
                data={
                    "attempt_summary": f"attempt-{self.action_runs}",
                    "candidate_result": f"candidate-{self.action_runs}",
                },
                raw_response="action",
                usage={},
            )

        if node_name == "RalphLoop Finish":
            return AgentResponse(
                data={"result": "ok", "attempts": self.action_runs},
                raw_response="finish",
                usage={},
            )

        return AgentResponse(
            data={"node": node_name},
            raw_response="default",
            usage={},
        )


class TestRalphLoopPattern:
    async def test_builtin_pattern_closes_the_loop(self, tmp_path):
        ws = tmp_path
        (ws / "memory").mkdir(exist_ok=True)
        (ws / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)
        from intent_claw.store import init_workspace_db
        init_workspace_db(ws)

        executor = _LoopExecutor()
        loop = AgentLoop(
            config=AideConfig(claw={"workspace": str(ws)}),
            executor=executor,
            workspace=ws,
        )

        assert loop.patterns.get("ralphloop") is not None

        from intent_claw.models.execution import PatternExecutionSpec

        request = ExecutionRequest(
            source="test", channel="cli", session_id="direct",
            content="solve this",
            execution=PatternExecutionSpec(pattern="ralphloop"),
            metadata={"sender_id": "user"},
        )
        decisions = 0

        async def _approve(self, ctx, state, action_node, action_result, edges, oracle_deps, **kwargs):
            nonlocal decisions
            if action_node.id == "run":
                decisions += 1
                if decisions < 2:
                    return AgentResponse(data=EvalReasoned(route_target="run"), message="", raw_response="", usage={})
                return AgentResponse(data=EvalReasoned(route_target="done"), message="", raw_response="", usage={})
            return AgentResponse(data=EvalReasoned(), message="", raw_response="", usage={})

        with patch.object(EvalNode, "_ai_evaluate", _approve):
            result = await loop.handle(request)

        # RESULT nodes now always execute (no prompt-literal gate). The
        # ``done`` node runs through ``RalphLoop Finish`` and produces the
        # final payload.
        assert result.data == {"result": "ok", "attempts": 2}
        assert result.execution_path == ["start", "run", "run", "done"]
        assert decisions == 2
        assert executor.nodes_seen.count("RalphLoop Action") == 2
        assert executor.nodes_seen.count("RalphLoop Finish") == 1
        assert "candidate-2" in executor.prompts_by_node["RalphLoop Finish"]
        assert "# previous-action-result" in executor.prompts_by_node["RalphLoop Finish"]
        assert "entry planner" in executor.systems_by_node["RalphLoop Start"]
        assert "persistent execution environment" in executor.systems_by_node["RalphLoop Action"]
        assert "final response" in executor.systems_by_node["RalphLoop Finish"]
        assert ("RalphLoop Start", False) in executor.allow_tools_seen
        assert ("RalphLoop Finish", False) in executor.allow_tools_seen
        assert all(
            allow_tools
            for node_name, allow_tools in executor.allow_tools_seen
            if node_name == "RalphLoop Action"
        )
        assert executor.schemas_seen
        # After the schema cleanup, every LLM turn sees exactly one of two
        # shapes: the free-text action/dialectics turn (``str``) or the
        # reasoning pass that produces title/summary (``TitleSummary``).
        from intent_core.models.agent import TitleSummary
        assert set(executor.schemas_seen) <= {str, TitleSummary}
        assert None not in executor.schemas_seen

