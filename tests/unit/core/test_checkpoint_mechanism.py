"""Unit tests for the checkpoint / eval mechanism.

Tests cover:
- Multi-checkpoint accumulation in the IntentContext mailbox
- EvalNode checkpoint extraction from the mailbox
- Checkpoint review dict structure (CheckpointReview model deleted)
- Review prompt formatting (single vs. multiple checkpoints)
- Dead code verification (removed control helpers stay removed)
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest

from intent_core.models.agent import AgentResponse
from intent_claw.models.checkpoint import CHECKPOINTS_KEY, Checkpoint
from intent_core.models.edge import Edge
from intent_core.models.eval_state import EvalReasoned
from intent_core.models.graph import SubGraph
from intent_core.models.node import Node, NodeType
from intent_core.runtime.context import IntentContext
from intent_core.runtime.nodes import EndNode, EvalNode, RunNode

# ── Helpers ────────────────────────────────────────────────────────────


def _make_checkpoint(
    *,
    kind: str = "review",
    title: str = "Test",
    content: str = "body",
    source_node_id: str = "act",
    created_at_step: int = 1,
) -> Checkpoint:
    return Checkpoint(
        kind=kind,
        title=title,
        content=content,
        source_node_id=source_node_id,
        created_at_step=created_at_step,
    )


def _make_minimal_graph() -> SubGraph:
    return SubGraph(
        name="g",
        description="t",
        nodes=[
            Node(
                id="start",
                type=NodeType.INTENTION,
                name="S",
                prompt="s",
                edges=[Edge(to="act", condition="go")],
            ),
            Node(
                id="act",
                type=NodeType.ACTION,
                name="Act",
                prompt="do",
                edges=[Edge(to="done", condition="done")],
            ),
            Node(
                id="done",
                type=NodeType.RESULT,
                name="Done",
                prompt="d",
                edges=[],
            ),
        ],
    )


def _make_eval_ctx(graph: SubGraph | None = None) -> SimpleNamespace:
    """Build the minimal ctx mock used by EvalNode methods."""
    if graph is None:
        graph = _make_minimal_graph()
    return SimpleNamespace(
        state=SimpleNamespace(
            apg_graph=graph,
            apg_context=IntentContext(user_intent=""),
        ),
    )


# ── TestMultiCheckpointAccumulation ────────────────────────────────────


class TestMultiCheckpointAccumulation:
    """Verify that IntentContext.append / take_list works for checkpoint lists."""

    def test_multiple_appends_accumulate_in_order(self) -> None:
        context = IntentContext(user_intent="test")

        cp1 = _make_checkpoint(title="First", created_at_step=1)
        cp2 = _make_checkpoint(title="Second", created_at_step=2)
        cp3 = _make_checkpoint(title="Third", created_at_step=3)

        context.append(CHECKPOINTS_KEY, cp1)
        context.append(CHECKPOINTS_KEY, cp2)
        context.append(CHECKPOINTS_KEY, cp3)

        result = context.take_list(CHECKPOINTS_KEY)

        assert len(result) == 3
        assert result[0].title == "First"
        assert result[1].title == "Second"
        assert result[2].title == "Third"

        # Mailbox should be empty after take_list
        assert context.take_list(CHECKPOINTS_KEY) == []

    def test_take_list_clears_mailbox(self) -> None:
        context = IntentContext(user_intent="test")
        context.append(CHECKPOINTS_KEY, _make_checkpoint(title="A"))
        context.append(CHECKPOINTS_KEY, _make_checkpoint(title="B"))

        first_take = context.take_list(CHECKPOINTS_KEY)
        assert len(first_take) == 2

        second_take = context.take_list(CHECKPOINTS_KEY)
        assert second_take == []

    def test_single_checkpoint_round_trip(self) -> None:
        context = IntentContext(user_intent="test")
        context.append(CHECKPOINTS_KEY, _make_checkpoint(title="Solo"))

        result = context.take_list(CHECKPOINTS_KEY)

        assert len(result) == 1
        assert result[0].title == "Solo"


# ── TestEvalNodeCheckpointExtraction ───────────────────────────────────


class TestCheckpointsTakenAsModels:
    """Verify checkpoints come from apg_context.take_list() as typed models.

    _extract_checkpoints() was deleted — checkpoints are now taken directly
    via ``apg_context.take_list("checkpoints")`` in EvalNode._evaluate().
    """

    def test_take_list_returns_models(self) -> None:
        ctx = _make_eval_ctx()
        checkpoints = [
            _make_checkpoint(title="Alpha", kind="plan", created_at_step=1),
            _make_checkpoint(title="Beta", kind="review", created_at_step=2),
            _make_checkpoint(title="Gamma", kind="audit", created_at_step=3),
        ]
        for checkpoint in checkpoints:
            ctx.state.apg_context.append(CHECKPOINTS_KEY, checkpoint)

        result = ctx.state.apg_context.take_list(CHECKPOINTS_KEY)

        assert len(result) == 3
        assert all(isinstance(cp, Checkpoint) for cp in result)
        assert result[0].title == "Alpha"
        assert result[0].kind == "plan"
        assert result[1].title == "Beta"
        assert result[1].kind == "review"
        assert result[2].title == "Gamma"
        assert result[2].kind == "audit"

    def test_take_list_empty_when_no_checkpoints(self) -> None:
        ctx = _make_eval_ctx()
        result = ctx.state.apg_context.take_list(CHECKPOINTS_KEY)
        assert result == []

    def test_extract_checkpoints_method_deleted(self) -> None:
        """Confirm _extract_checkpoints no longer exists on EvalNode."""
        node = EvalNode()
        assert not hasattr(node, "_extract_checkpoints")


# ── TestCheckpointReviewsParsing ───────────────────────────────────────


class TestCheckpointReviewModel:
    """Verify checkpoint review state is modeled separately from final routing."""

    def test_checkpoint_review_uses_title_as_ref(self) -> None:
        review = {"title": "Plan", "feedback": "Proceed"}

        assert review["title"] == "Plan"
        assert review["feedback"] == "Proceed"
        assert "checkpoint_ref" not in review
        assert "reasoning" not in review

    def test_eval_reasoned_contains_route_target(self) -> None:
        reasoned = EvalReasoned(title="Summary", summary="ok", route_target="done")

        assert reasoned.route_target == "done"
        assert reasoned.title == "Summary"
        assert reasoned.summary == "ok"
        # reasoning / route_reasoning fields were removed — rationale lives
        # in the LLM's surrounding natural-language text, not on the model.
        assert not hasattr(reasoned, "reasoning")
        assert not hasattr(reasoned, "route_reasoning")
        assert not hasattr(reasoned, "checkpoint_reviews")


# ── TestEvalReviewTemplate ─────────────────────────────────────────────


class TestEvalReviewTemplate:
    """Verify ``eval_review.md`` jinja template renders checkpoints + routes."""

    @staticmethod
    def _loader():
        from pathlib import Path

        from intent_core.prompt_loader import PromptLoader

        return PromptLoader(
            [Path(__file__).resolve().parents[3] / "resources" / "prompts"]
        )

    def test_frontmatter_declares_builtin_section(self) -> None:
        meta = self._loader().meta("eval_review")
        assert meta.get("section") == "evaluation"
        assert meta.get("builtin") is True

    def test_single_checkpoint_renders_numbered_entry(self) -> None:
        cp = Checkpoint(
            kind="review",
            title="Plan Overview",
            content="Step-by-step plan here",
            source_node_id="act",
            created_at_step=1,
        )

        prompt = self._loader().render(
            "eval_review",
            action_name="Act",
            action_id="act",
            user_intent="test",
            node_goal="do",
            action_message="action output",
            action_data=None,
            checkpoints=[cp],
            criteria=None,
            remaining_budget=None,
            max_steps=None,
            delivery_conditions="",
            routes=["  - `done` -> Done"],
            valid_target_ids=["done"],
        )

        assert "Plan Overview" in prompt
        assert "Step-by-step plan here" in prompt
        assert "**1. Plan Overview**" in prompt
        assert "### Step 2: Routing Decision" in prompt
        assert "`done`" in prompt
        assert "Write the review in your response as plain text" in prompt
        assert "python_exec" not in prompt
        assert "evaluation(" not in prompt
        assert "route_target" in prompt

    def test_multiple_checkpoints_render_by_title(self) -> None:
        checkpoints = [
            Checkpoint(
                kind="plan",
                title="Plan",
                content="Plan content",
                source_node_id="act",
                created_at_step=1,
            ),
            Checkpoint(
                kind="review",
                title="Review",
                content="Review content",
                source_node_id="act",
                created_at_step=2,
            ),
            Checkpoint(
                kind="audit",
                title="Audit",
                content="Audit content",
                source_node_id="act",
                created_at_step=3,
            ),
        ]

        prompt = self._loader().render(
            "eval_review",
            action_name="Act",
            action_id="act",
            user_intent="test",
            node_goal="do",
            action_message="action output",
            action_data=None,
            checkpoints=checkpoints,
            criteria=None,
            remaining_budget=None,
            max_steps=None,
            delivery_conditions="",
            routes=["  - `done` -> Done"],
            valid_target_ids=["done"],
        )

        assert "**1. Plan**" in prompt
        assert "**2. Review**" in prompt
        assert "**3. Audit**" in prompt
        assert "Write the review in your response as plain text" in prompt
        assert "python_exec" not in prompt
        assert "evaluation(" not in prompt

    def test_without_checkpoints_still_requires_route(self) -> None:
        prompt = self._loader().render(
            "eval_review",
            action_name="Act",
            action_id="act",
            user_intent="test",
            node_goal="do",
            action_message="action output",
            action_data=None,
            checkpoints=[],
            criteria=None,
            remaining_budget=None,
            max_steps=None,
            delivery_conditions="",
            routes=["  - `done` -> Done"],
            valid_target_ids=["done"],
        )

        assert "### Checkpoints" not in prompt
        assert "### Decision — Required" in prompt
        assert "`done`" in prompt
        assert "evaluation(" not in prompt
        assert "route_target" in prompt

    def test_hitl_resolved_skips_evaluation_calls(self) -> None:
        cp = Checkpoint(
            kind="plan",
            title="Alpha Plan",
            content="plan body",
            source_node_id="act",
            created_at_step=1,
            human_feedback="approve",
        )

        prompt = self._loader().render(
            "eval_review",
            action_name="Act",
            action_id="act",
            user_intent="test",
            node_goal="do",
            action_message="done",
            action_data=None,
            checkpoints=[cp],
            skip_evaluation=True,
            criteria=None,
            remaining_budget=None,
            max_steps=None,
            delivery_conditions="",
            routes=["  - `done` -> Done"],
            valid_target_ids=["done"],
        )

        assert "Human feedback: approve" in prompt
        assert "route_target" in prompt
        assert "Checkpoint Review" not in prompt


class TestWorkflowCheckpointExecution:
    @pytest.mark.asyncio
    async def test_run_node_ends_after_result_node_execution(self) -> None:
        result_node = Node(
            id="done",
            type=NodeType.RESULT,
            name="Done",
            prompt='Use `submit_checkpoint("review", title, content)` before finishing.',
            edges=[],
        )

        class _State:
            current_apg_node = result_node
            pushed: list[AgentResponse] = []

            async def run_action_node(self, *_args, **_kwargs) -> AgentResponse:
                return AgentResponse(message="result")

            def push_result(self, result: AgentResponse) -> None:
                self.pushed.append(result)

        next_node = await RunNode().run(SimpleNamespace(state=_State(), deps=None))

        assert isinstance(next_node, EndNode)


# ── TestDeadCodeVerification ───────────────────────────────────────────


class TestDeadCodeVerification:
    """Ensure removed control helpers stay removed from the codebase."""

    def test_request_early_exit_not_in_control(self) -> None:
        import intent_core.runtime.control as ctrl

        assert not hasattr(ctrl, "request_early_exit")

    def test_consume_pending_raise_not_in_control(self) -> None:
        import intent_core.runtime.control as ctrl

        assert not hasattr(ctrl, "consume_pending_raise")

    def test_pydantic_executor_no_pending_raise(self) -> None:
        from intent_core.executor.pydantic import PydanticExecutor

        src = inspect.getsource(PydanticExecutor)
        assert "pending_raise" not in src


# ── TestSessionSinkAppliesReview ───────────────────────────────────────


class TestSessionSinkAppliesReview:
    """``SessionIndexSink._apply_review_to_checkpoints`` writes the review
    back onto the matching checkpoint entry so the UI can render it.
    """

    @staticmethod
    def _make_row(checkpoints: list[Checkpoint]) -> object:
        from intent_claw.workspace.db import SessionRecord

        row = SessionRecord(session_id="test-session")
        row.set_checkpoints(checkpoints)
        return row

    @staticmethod
    def _make_event(entity_id: str, feedback: str) -> object:
        from intent_claw.models.checkpoint import CheckpointFeedbackEvent

        return CheckpointFeedbackEvent(
            entity_id=entity_id,
            reviewer="human",
            feedback=feedback,
        )

    def test_submitted_checkpoint_is_indexed(self) -> None:
        from intent_claw.models.checkpoint import Checkpoint
        from intent_claw.models.checkpoint import CheckpointSubmittedEvent
        from intent_claw.session.index_sink import SessionIndexSink

        row = self._make_row([])
        SessionIndexSink._apply_submitted_checkpoint(
            row,
            CheckpointSubmittedEvent(
                checkpoint=Checkpoint(
                    entity_id="cp-1",
                    kind="plan",
                    title="Plan",
                    content="Review this plan",
                    options=["Approve"],
                ),
            ),
        )

        cps = [cp.model_dump(mode="json") for cp in row.get_checkpoints()]
        assert cps == [
            {
                "kind": "plan",
                "title": "Plan",
                "content": "Review this plan",
                "options": ["Approve"],
                "labels": [],
                "source_node_id": "",
                "created_at_step": 0,
                "human_feedback": "",
                "entity_id": "cp-1",
                "execution_id": "",
                "resume_decision": None,
            },
        ]

    def test_review_event_object_feedback_matches_entity(self) -> None:
        from intent_claw.session.index_sink import SessionIndexSink

        row = self._make_row([Checkpoint(entity_id="cp-1", title="Plan")])
        SessionIndexSink._apply_review_to_checkpoints(
            row,
            self._make_event("cp-1", "Selected option: Approve"),
        )

        assert row.get_checkpoints()[0].human_feedback == "Selected option: Approve"

    def test_final_outbound_preserves_failed_runtime_status(self) -> None:
        from types import SimpleNamespace

        from intent_claw.models.session import SessionStatus
        from intent_claw.session.index_sink import SessionIndexSink
        from intent_core.models.event import ClawOutboundEvent, OutboundKind

        row = SimpleNamespace(
            status=SessionStatus.FAILED, result="", error="Awaiting HITL"
        )
        SessionIndexSink._update_row(
            row,
            event=ClawOutboundEvent(
                channel="task",
                session_id="sess-1",
                content="done",
                kind=OutboundKind.FINAL,
            ),
            timestamp="t",
        )

        assert row.status == SessionStatus.FAILED
        assert row.result == "done"
        assert row.error == "Awaiting HITL"

    def test_final_outbound_preserves_suspended_status(self) -> None:
        from types import SimpleNamespace

        from intent_claw.models.session import SessionStatus
        from intent_claw.session.index_sink import SessionIndexSink
        from intent_core.models.event import ClawOutboundEvent, OutboundKind

        row = SimpleNamespace(status=SessionStatus.SUSPENDED, result="", error=None)
        SessionIndexSink._update_row(
            row,
            event=ClawOutboundEvent(
                channel="task",
                session_id="sess-1",
                content="Waiting for checkpoint review",
                kind=OutboundKind.FINAL,
            ),
            timestamp="t",
        )

        assert row.status == SessionStatus.SUSPENDED
        assert row.result == "Waiting for checkpoint review"
        assert row.error is None

    def test_suspended_execution_is_indexed_without_error(self) -> None:
        from types import SimpleNamespace

        from intent_claw.models.session import SessionStatus
        from intent_claw.session.index_sink import SessionIndexSink
        from intent_core.models.event import ExecutionCompleteEvent

        row = SimpleNamespace(status=SessionStatus.ACTIVE, result="", error=None)
        SessionIndexSink._update_row(
            row,
            event=ExecutionCompleteEvent(
                step_count=2,
                success=True,
                error_message=None,
                status="suspended",
            ),
            timestamp="t",
        )

        assert row.status == SessionStatus.SUSPENDED
        assert row.error is None

    def test_writes_feedback_into_matching_entity(self) -> None:
        from intent_claw.session.index_sink import SessionIndexSink

        row = self._make_row(
            [
                Checkpoint(entity_id="cp-1", title="Plan"),
                Checkpoint(entity_id="cp-2", title="Review"),
            ]
        )
        SessionIndexSink._apply_review_to_checkpoints(
            row,
            self._make_event("cp-1", "looks good"),
        )
        cps = row.get_checkpoints()
        assert cps[0].human_feedback == "looks good"
        assert cps[1].human_feedback == ""

    def test_skips_when_feedback_already_present(self) -> None:
        from intent_claw.session.index_sink import SessionIndexSink

        row = self._make_row(
            [
                Checkpoint(
                    entity_id="cp-1", title="Plan", human_feedback="human says ok"
                ),
            ]
        )
        SessionIndexSink._apply_review_to_checkpoints(
            row,
            self._make_event("cp-1", "ai says ok"),
        )
        assert row.get_checkpoints()[0].human_feedback == "human says ok"

    def test_no_match_leaves_row_unchanged(self) -> None:
        from intent_claw.session.index_sink import SessionIndexSink

        row = self._make_row([Checkpoint(entity_id="cp-1", title="Plan")])
        original = row.checkpoints_json
        SessionIndexSink._apply_review_to_checkpoints(
            row,
            self._make_event("unknown", "anything"),
        )
        assert row.checkpoints_json == original
