"""Tests for evaluate routing, checkpoint boundaries, and AI-first approval flow."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from intent_core.models.agent import AgentResponse
from intent_core.models.edge import Edge
from intent_core.models.graph import SubGraph
from intent_core.models.node import Node, NodeType
from intent_core.runtime.context import IntentContext
from intent_core.runtime.event import EventBus
from intent_core.runtime.nodes import EvalNode, IntentNode, RunNode
from intent_core.runtime.state import SupervisorState
from intent_claw.models.execution import PatternExecutionSpec
from intent_claw.models.task import TaskCreate, TaskInfo, TaskRecord, TaskUpdate
from intent_claw.task.store import TaskStore
from intent_claw.store import init_global_db, reset_engines, set_global_root


def _setup_db(tmp_path: Path) -> TaskStore:
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    return TaskStore()


def _make_record(**overrides) -> TaskRecord:
    defaults = dict(
        id="t-auto",
        name="auto-task",
        workspace="ws1",
        description="Evaluate config task",
        task_md="",
        session_mode="new",
        enabled=True,
        created_at="2025-01-01T00:00:00Z",
        updated_at="2025-01-01T00:00:00Z",
    )
    defaults.update(overrides)
    return TaskRecord(**defaults)


class TestEvaluateModels:
    def test_task_create_defaults_to_hitl(self) -> None:
        task = TaskCreate(name="test")
        assert task.default_evaluate_mode == "hitl"
        assert task.default_evaluate_resources == []
        assert task.node_evaluate_modes == {}
        assert task.node_evaluate_resources == {}

    def test_task_create_with_evaluate_config(self) -> None:
        task = TaskCreate(
            name="test",
            default_evaluate_mode="autoapprove",
            default_evaluate_resources=["prompt:task-review"],
            node_evaluate_modes={"plan": "autoapprove", "review": "hitl"},
            node_evaluate_resources={"plan": ["Steps are clear and actionable"]},
        )
        assert task.default_evaluate_mode == "autoapprove"
        assert task.default_evaluate_resources == ["prompt:task-review"]
        assert task.node_evaluate_modes == {
            "plan": "autoapprove",
            "review": "hitl",
        }
        assert task.node_evaluate_resources == {
            "plan": ["Steps are clear and actionable"],
        }

    def test_task_update_uses_optional_evaluate_fields(self) -> None:
        update = TaskUpdate()
        assert update.default_evaluate_mode is None
        assert update.default_evaluate_resources is None
        assert update.node_evaluate_modes is None
        assert update.node_evaluate_resources is None

    def test_task_info_and_record_defaults(self) -> None:
        info = TaskInfo(id="x", name="x")
        record = _make_record()
        assert info.default_evaluate_mode == "hitl"
        assert info.default_evaluate_resources == []
        assert record.default_evaluate_mode == "hitl"
        assert record.default_evaluate_resources == []


class TestEvaluateExecutionSpec:
    def test_pattern_execution_spec_defaults(self) -> None:
        spec = PatternExecutionSpec()
        assert spec.default_evaluate_mode is None
        assert spec.default_evaluate_resources is None
        assert spec.node_evaluate_modes == {}
        assert spec.node_evaluate_resources == {}

    def test_record_to_execution_spec_uses_evaluate_fields(self) -> None:
        record = _make_record(
            default_evaluate_mode="autoapprove",
            default_evaluate_resources=["prompt:task-review"],
            node_evaluate_modes={"plan": "autoapprove"},
            node_evaluate_resources={"plan": ["clear steps"]},
        )
        spec = record.to_execution_spec()
        assert spec.default_evaluate_mode == "autoapprove"
        assert spec.default_evaluate_resources == ["prompt:task-review"]
        assert spec.node_evaluate_modes == {"plan": "autoapprove"}
        assert spec.node_evaluate_resources == {"plan": ["clear steps"]}
        assert spec.task_id == "t-auto"

    def test_record_to_info_uses_evaluate_fields(self) -> None:
        record = _make_record(
            default_evaluate_mode="autoapprove",
            default_evaluate_resources=["prompt:task-review"],
            node_evaluate_modes={"plan": "autoapprove"},
        )
        info = record.to_info()
        assert info.default_evaluate_mode == "autoapprove"
        assert info.default_evaluate_resources == ["prompt:task-review"]
        assert info.node_evaluate_modes == {"plan": "autoapprove"}


class TestEvaluateDB:
    def test_save_and_load(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        record = _make_record(
            default_evaluate_mode="autoapprove",
            default_evaluate_resources=["prompt:task-review"],
            node_evaluate_modes={"plan": "autoapprove"},
            node_evaluate_resources={"plan": ["Steps are clear"]},
        )
        store.save(record)

        loaded = store.get("t-auto")
        assert loaded is not None
        assert loaded.default_evaluate_mode == "autoapprove"
        assert loaded.default_evaluate_resources == ["prompt:task-review"]
        assert loaded.node_evaluate_modes == {"plan": "autoapprove"}
        assert loaded.node_evaluate_resources == {"plan": ["Steps are clear"]}

    def test_update_canonicalizes_hitl_resources(self, tmp_path: Path) -> None:
        store = _setup_db(tmp_path)
        store.save(_make_record())

        update = TaskUpdate(
            default_evaluate_mode="hitl",
            default_evaluate_resources=["prompt:should-be-dropped"],
            node_evaluate_modes={"plan": "hitl"},
            node_evaluate_resources={"plan": ["also dropped"]},
        )
        store.update("t-auto", update)

        loaded = store.get("t-auto")
        assert loaded is not None
        assert loaded.default_evaluate_mode == "hitl"
        assert loaded.default_evaluate_resources == []
        assert loaded.node_evaluate_modes == {"plan": "hitl"}
        assert loaded.node_evaluate_resources == {}


class TestCheckpointImpl:
    @pytest.mark.anyio
    async def test_checkpoint_impl_does_not_early_exit(self) -> None:
        """Checkpoint should NOT request early exit — action continues."""
        from intent_core.runtime.context import IntentContext

        apg_ctx = IntentContext()
        with patch(
            "intent_claw.tools.checkpoint.get_apg_context",
            return_value=apg_ctx,
        ):
            from resources.tools.checkpoint.checkpoint import submit_checkpoint

            result = await submit_checkpoint(
                kind="plan", title="Plan", content="content"
            )
            assert result == "Checkpoint 'Plan' submitted. Continue working."
            # Verify checkpoint was appended to mailbox
            checkpoints = apg_ctx.take_list("checkpoints")
            assert len(checkpoints) == 1
            assert checkpoints[0].title == "Plan"

    @pytest.mark.anyio
    async def test_checkpoint_impl_publishes_domain_events(self, tmp_path) -> None:
        from pathlib import Path

        from intent_claw.context import ContextAwareEventBus
        from intent_claw.models.checkpoint import CheckpointSubmittedEvent
        from intent_claw.tools.context import ToolContext, _on_report
        from intent_claw.models.runtime import RequestContext
        from resources.tools.checkpoint.checkpoint import submit_checkpoint
        from intent_core.runtime.context import IntentContext
        from intent_core.runtime.event import EventBus
        from intent_core.runtime.telemetry import activate_execution, activate_node

        real_bus = EventBus()
        context_bus = ContextAwareEventBus(real_bus)
        seen = []
        real_bus.subscribe_all(lambda ev: seen.append(ev))

        apg_ctx = IntentContext(user_intent="verify checkpoint")
        reports = []
        report_token = _on_report.set(lambda checkpoint: reports.append(checkpoint))
        tool_token = ToolContext(
            workspace=Path(tmp_path),
            request=RequestContext(
                channel="verify-channel",
                session_id="verify-session",
                metadata={
                    "channel": "verify-channel",
                    "session_id": "verify-session",
                    "_current_step": 7,
                    "_evaluate_mode": "hitl",
                },
            ),
            event_bus=context_bus,
        ).apply()
        try:
            with activate_execution("exec-verify"):
                with activate_node("node-verify", "Verify Node", apg_context=apg_ctx):
                    result = await submit_checkpoint(
                        kind="plan",
                        title="Verify Plan",
                        content="body content",
                        options=["Approve", "Revise"],
                        labels=["security", "plan"],
                    )
            await real_bus.flush(timeout=5.0)
        finally:
            ToolContext.restore(tool_token)
            _on_report.reset(report_token)

        checkpoints = apg_ctx.peek_list("checkpoints")
        submitted = [ev for ev in seen if isinstance(ev, CheckpointSubmittedEvent)]

        assert result == "Checkpoint 'Verify Plan' submitted. Continue working."
        assert len(checkpoints) == 1
        assert checkpoints[0].title == "Verify Plan"
        assert checkpoints[0].source_node_id == "node-verify"
        assert checkpoints[0].created_at_step == 7
        assert len(reports) == 1
        assert reports[0] == checkpoints[0]
        assert reports[0].labels == ["security", "plan"]
        assert len(submitted) == 1
        assert submitted[0].entity_id == checkpoints[0].entity_id
        assert apg_ctx.peek("_pause_requested") == (
            "Awaiting HITL feedback for 'Verify Plan' (node: Verify Node)"
        )


class TestEvalPromptBudgeting:
    @staticmethod
    def _make_ant_state(
        *, current_step: int, max_steps: int
    ) -> tuple[SupervisorState, Node]:
        done = Node(
            id="done",
            type=NodeType.RESULT,
            name="Done",
            prompt="Return result",
        )
        deposit = Node(
            id="deposit",
            type=NodeType.ACTION,
            name="Deposit Pheromones",
            prompt="Deposit findings",
            edges=[Edge(to="done", condition="pheromones deposited")],
        )
        step = Node(
            id="step",
            type=NodeType.ACTION,
            name="Step Forward",
            prompt="Explore toward the flag",
            edges=[
                Edge(
                    to="step",
                    condition="flag not found and promising directions remain",
                ),
                Edge(
                    to="deposit",
                    condition="flag found, dead end, or no more directions",
                ),
            ],
        )
        sense = Node(
            id="sense",
            type=NodeType.INTENTION,
            name="Sense",
            prompt="Read memory",
            edges=[Edge(to="step", condition="pheromones sensed")],
        )
        graph = SubGraph(
            name="ant_colony",
            description="budgeted routing test",
            max_steps=max_steps,
            nodes=[sense, step, deposit, done],
        )
        state = SupervisorState(
            apg_context=IntentContext(user_intent="find the flag"),
            apg_graph=graph,
            current_apg_node=step,
            current_step=current_step,
        )
        return state, step

    @staticmethod
    def _render(state: SupervisorState, step: Node, *, message: str) -> str:
        from pathlib import Path

        from intent_core.prompt_loader import PromptLoader

        loader = PromptLoader(
            [Path(__file__).resolve().parents[3] / "resources" / "prompts"]
        )
        return loader.render(
            "eval_review",
            action_name=step.name,
            action_id=step.id,
            user_intent=state.apg_context.user_intent or "",
            node_goal=step.prompt or "",
            action_message=message,
            action_data=None,
            pending_checkpoints=[],
            criteria=None,
            remaining_budget=EvalNode._remaining_step_budget(state),
            max_steps=state.apg_graph.max_steps if state.apg_graph else None,
            delivery_conditions=EvalNode._get_delivery_conditions(state),
            routes=EvalNode._format_route_list(step.edges, state),
        )

    def test_review_prompt_includes_remaining_budget_and_route_feasibility(
        self,
    ) -> None:
        state, step = self._make_ant_state(current_step=13, max_steps=15)
        prompt = self._render(
            state, step, message="No flag yet, but one exploit path looks promising."
        )

        assert "### Budget" in prompt
        assert "2 steps remaining (of 15)" in prompt
        assert "Prefer completion-oriented routes" in prompt
        assert "`step` -> Step Forward" in prompt
        assert "exceeds budget" in prompt
        assert "`deposit` -> Deposit Pheromones" in prompt
        assert "within budget" in prompt

    def test_review_prompt_includes_routes_section(self) -> None:
        state, step = self._make_ant_state(current_step=2, max_steps=15)
        prompt = self._render(state, step, message="Exploit path looks promising.")

        assert "### Routes" in prompt
        assert "__end__" not in prompt


class TestNodeApprovalEvent:
    def test_node_approval_event(self) -> None:
        from intent_core.models.event import NodeApprovalEvent

        event = NodeApprovalEvent(
            node_id="plan",
            node_name="Create Plan",
            verdict="approve",
            reviewer="dialectics",
            reasoning="Plan is comprehensive",
            attempt=1,
        )
        assert event.verdict == "approve"
