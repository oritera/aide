from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from intent_claw.models.checkpoint import Checkpoint
from intent_core.models.eval_state import EvalReasoned
from intent_core.models.edge import Edge
from intent_core.models.graph import SubGraph
from intent_core.models.node import Node, NodeType
from intent_core.prompt_loader import PromptLoader
from intent_core.runtime.context import IntentContext
from intent_core.runtime.exceptions import ErrorException, RaiseException
from intent_core.models.agent import AgentResponse
from intent_core.runtime.nodes import EvalNode, RunNode
from intent_core.runtime.state import SupervisorState


_RESOURCE_PROMPTS = Path(__file__).resolve().parents[3] / "resources" / "prompts"


def _prompt_loader() -> PromptLoader:
    return PromptLoader([_RESOURCE_PROMPTS])


def _render_eval_review(
    state: SupervisorState,
    action_node,
    action_result: AgentResponse,
    edges,
    *,
    checkpoints: list[Checkpoint] | None = None,
    criteria: str | None = None,
) -> str:
    """Mirror of ``EvalNode._ai_evaluate`` template variable preparation."""
    valid_target_ids = sorted({e.to_node for e in edges})
    return _prompt_loader().render(
        "eval_review",
        action_name=action_node.name,
        action_id=action_node.id,
        user_intent=state.apg_context.user_intent or "",
        node_goal=(action_node.prompt or "(no node prompt)")[:1200],
        action_message=action_result.message or "",
        action_data=action_result.data,
        checkpoints=checkpoints or [],
        criteria=criteria,
        remaining_budget=EvalNode._remaining_step_budget(state),
        max_steps=state.apg_graph.max_steps if state.apg_graph else None,
        delivery_conditions=EvalNode._get_delivery_conditions(state),
        routes=EvalNode._format_route_list(edges, state),
        valid_target_ids=valid_target_ids,
    )


# ── Checkpoint + HITL tests ────────────────────────────────────────


@pytest.mark.asyncio
async def test_autoapprove_checkpoint_does_not_mark_session_pending() -> None:
    checkpoint = Checkpoint(
        kind="review",
        title="Coverage",
        content="checkpoint body",
        source_node_id="run_action",
        created_at_step=1,
    )
    graph = SubGraph(
        name="test",
        description="test",
        metadata={"evaluate_modes": {"run_action": "autoapprove"}},
        nodes=[
            Node(id="start", type=NodeType.INTENTION, name="Start", prompt="go",
                 edges=[Edge(to="run_action", condition="always")]),
            Node(id="run_action", type=NodeType.ACTION, name="Run Action", prompt="run"),
        ],
    )
    state = SupervisorState(
        apg_context=IntentContext(user_intent=""),
        apg_graph=graph,
        current_apg_node=graph.get_node_by_id("run_action"),
    )
    ctx = SimpleNamespace(
        state=state,
        deps=SimpleNamespace(
            request_metadata={},
            event_bus=None,
        ),
    )
    ctx.state.apg_context.append("checkpoints", checkpoint.model_dump(mode="json"))
    node = EvalNode()

    async def fake_ai_evaluate(*args, **kwargs) -> AgentResponse:
        return AgentResponse(
            data=EvalReasoned(route_target="done"),
            message="evaluation complete",
            raw_response="",
            usage={},
        )

    node._publish_eval_start = lambda *args, **kwargs: None  # type: ignore[method-assign]
    node._ai_evaluate = fake_ai_evaluate  # type: ignore[method-assign]

    eval_response, pending_list = await node._evaluate(
        ctx,
        state,
        graph.get_node_by_id("run_action"),
        AgentResponse(message="done"),
        [],
        SimpleNamespace(),
    )

    assert isinstance(eval_response.data, EvalReasoned)
    assert eval_response.data.route_target == "done"
    assert len(pending_list) == 1


@pytest.mark.asyncio
async def test_run_node_returns_evalnode_even_with_pending_checkpoint() -> None:
    """RunNode no longer gates on checkpoint state."""
    from intent_claw.models.checkpoint import CHECKPOINTS_KEY

    checkpoint = Checkpoint(
        kind="review",
        title="Coverage",
        content="checkpoint body",
        source_node_id="run_action",
        created_at_step=1,
    )
    action_node = Node(
        id="run_action", type=NodeType.ACTION, name="Run Action", prompt="run",
        edges=[Edge(to="done", condition="always")],
    )
    graph = SubGraph(
        name="test",
        description="test",
        metadata={"evaluate_modes": {"run_action": "hitl"}},
        nodes=[
            Node(id="start", type=NodeType.INTENTION, name="Start", prompt="go",
                 edges=[Edge(to="run_action", condition="always")]),
            action_node,
            Node(id="done", type=NodeType.RESULT, name="Done", prompt="d", edges=[]),
        ],
    )
    state = SupervisorState(
        apg_context=IntentContext(user_intent=""),
        apg_graph=graph,
        current_apg_node=action_node,
    )
    state.apg_context.append(CHECKPOINTS_KEY, checkpoint.model_dump(mode="json"))

    class _State:
        current_apg_node = action_node
        pushed: list[AgentResponse] = []

        async def run_action_node(self, *_args, **_kwargs) -> AgentResponse:
            return AgentResponse(message="done")

        def push_result(self, result: AgentResponse) -> None:
            self.pushed.append(result)

    next_node = await RunNode().run(SimpleNamespace(state=_State(), deps=SimpleNamespace()))

    assert isinstance(next_node, EvalNode)


@pytest.mark.asyncio
async def test_evalnode_suspends_for_unresolved_hitl_checkpoint() -> None:
    """Pause guard at EvalNode.run() entry suspends when request_pause() was called."""
    action_node = Node(
        id="run_action", type=NodeType.ACTION, name="Run Action", prompt="run",
        edges=[Edge(to="done", condition="always")],
    )
    graph = SubGraph(
        name="test",
        description="test",
        metadata={"evaluate_modes": {"run_action": "hitl"}},
        nodes=[
            Node(id="start", type=NodeType.INTENTION, name="Start", prompt="go",
                 edges=[Edge(to="run_action", condition="always")]),
            action_node,
            Node(id="done", type=NodeType.RESULT, name="Done", prompt="d", edges=[]),
        ],
    )
    state = SupervisorState(
        apg_context=IntentContext(user_intent=""),
        apg_graph=graph,
        current_apg_node=action_node,
    )
    # Simulate what the checkpoint tool does during action execution:
    # it calls request_pause() on the apg_context.
    state.apg_context.request_pause(
        "Awaiting HITL feedback for 'Coverage' (node: Run Action)"
    )
    # Push a dummy last_result so state.last_result() returns something
    state.push_result(AgentResponse(message="done"))

    ctx = SimpleNamespace(
        state=state,
        deps=SimpleNamespace(
            request_metadata={},
            event_bus=None,
        ),
    )

    node = EvalNode()

    from intent_core.models.events._base import RaiseReason
    with pytest.raises(RaiseException) as exc_info:
        await node.run(ctx)

    assert exc_info.value.reason == RaiseReason.SUSPENDED
    assert "Awaiting HITL feedback" in exc_info.value.execution_summary


@pytest.mark.asyncio
async def test_hitl_checkpoint_with_feedback_stays_in_evalnode() -> None:
    """Resolved checkpoints do not suspend and flow through EvalNode."""
    from intent_claw.models.checkpoint import CHECKPOINTS_KEY

    checkpoint = Checkpoint(
        kind="review",
        title="Resolved",
        content="checkpoint body",
        source_node_id="run_action",
        created_at_step=1,
        human_feedback="approve",
    )
    action_node = Node(
        id="run_action", type=NodeType.ACTION, name="Run Action", prompt="run",
        edges=[Edge(to="done", condition="always")],
    )
    graph = SubGraph(
        name="test",
        description="test",
        metadata={"evaluate_modes": {"run_action": "hitl"}},
        nodes=[
            Node(id="start", type=NodeType.INTENTION, name="Start", prompt="go",
                 edges=[Edge(to="run_action", condition="always")]),
            action_node,
            Node(id="done", type=NodeType.RESULT, name="Done", prompt="d", edges=[]),
        ],
    )
    state = SupervisorState(
        apg_context=IntentContext(user_intent=""),
        apg_graph=graph,
        current_apg_node=action_node,
    )
    state.apg_context.append(CHECKPOINTS_KEY, checkpoint.model_dump(mode="json"))

    ctx = SimpleNamespace(
        state=state,
        deps=SimpleNamespace(
            request_metadata={},
            event_bus=None,
            oracle=SimpleNamespace(dialectics=lambda **kwargs: None),
            system_prompt=None,
            prompt_loader=_prompt_loader(),
        ),
    )

    node = EvalNode()
    called = {"ai": 0}

    async def fake_ai_evaluate(*args, **kwargs) -> AgentResponse:
        called["ai"] += 1
        return AgentResponse(
            data=EvalReasoned(route_target="done"),
            message="evaluation complete",
            raw_response="",
            usage={},
        )

    node._publish_eval_start = lambda *args, **kwargs: None  # type: ignore[method-assign]
    node._ai_evaluate = fake_ai_evaluate  # type: ignore[method-assign]

    eval_response, pending_list = await node._evaluate(
        ctx,
        state,
        action_node,
        AgentResponse(message="done"),
        action_node.edges,
        SimpleNamespace(),
    )

    assert called["ai"] == 1
    assert isinstance(eval_response.data, EvalReasoned)
    assert len(pending_list) == 1


# ── Prompt tests ───────────────────────────────────────────────────


def test_review_prompt_allows_finish_when_target_is_temporarily_unavailable() -> None:
    action_node = Node(
        id="spread",
        type=NodeType.ACTION,
        name="Spread & Flow",
        prompt="Probe target",
        edges=[
            Edge(to="spread", condition="frontiers remain and objective not reached"),
            Edge(to="crystallize", condition="objective reached or all frontiers exhausted"),
        ],
    )
    state = SupervisorState(
        apg_context=IntentContext(user_intent="get the flag"),
        apg_graph=SubGraph(
            name="slime",
            description="test",
            nodes=[
                Node(
                    id="seed",
                    type=NodeType.INTENTION,
                    name="Seed",
                    prompt="seed",
                    edges=[Edge(to="spread", condition="seeded")],
                ),
                action_node,
                Node(
                    id="crystallize",
                    type=NodeType.RESULT,
                    name="Crystallize",
                    prompt="finalize",
                    edges=[],
                ),
            ],
            max_steps=6,
        ),
        current_apg_node=action_node,
        current_step=4,
    )

    prompt = _render_eval_review(
        state, action_node,
        AgentResponse(message="GET / and calc.php both return 502"),
        action_node.edges,
    )

    assert "GET / and calc.php both return 502" in prompt
    assert "Prefer completion-oriented routes" in prompt


def test_review_prompt_uses_structured_output_instructions() -> None:
    """Verify the rendered eval_review template references route_target."""
    action_node = Node(
        id="act",
        type=NodeType.ACTION,
        name="Act",
        prompt="do work",
        edges=[Edge(to="done", condition="done")],
    )
    state = SupervisorState(
        apg_context=IntentContext(user_intent="test"),
        apg_graph=SubGraph(name="g", description="t", nodes=[
            Node(id="start", type=NodeType.INTENTION, name="S", prompt="s", edges=[Edge(to="act", condition="start")]),
            action_node,
            Node(id="done", type=NodeType.RESULT, name="Done", prompt="d", edges=[]),
        ]),
        current_apg_node=action_node,
    )

    # With a pending checkpoint, Evaluation Protocol is included.
    cp = Checkpoint(
        kind="review", title="Sample", content="content",
        source_node_id="act", created_at_step=1,
    )
    prompt = _render_eval_review(
        state, action_node, AgentResponse(message="ok"), action_node.edges,
        checkpoints=[cp],
    )

    assert "### Step 2: Routing Decision" in prompt
    assert "**1. Sample**" in prompt
    assert "Write the review in your response as plain text" in prompt
    assert "python_exec" not in prompt
    assert "evaluation(" not in prompt
    assert "### Routes" in prompt
    assert "__end__" not in prompt


def test_review_prompt_surfaces_resume_guidance_without_parsing_feedback() -> None:
    action_node = Node(
        id="plan",
        type=NodeType.ACTION,
        name="Create Plan",
        prompt=(
            "If the session context shows that an approved PRR plan already exists "
            "and this turn is a continue/approve resume, do NOT submit a new plan. "
            "Reuse the approved plan and let the workflow continue to execute_step."
        ),
        edges=[
            Edge(to="plan", condition="plan needs refinement"),
            Edge(to="execute_step", condition="plan ready"),
        ],
    )
    state = SupervisorState(
        apg_context=IntentContext(user_intent="resume after approval"),
        apg_graph=SubGraph(
            name="g",
            description="t",
            nodes=[
                Node(id="start", type=NodeType.INTENTION, name="S", prompt="s", edges=[Edge(to="plan", condition="go")]),
                action_node,
                Node(id="execute_step", type=NodeType.ACTION, name="Execute Step", prompt="run", edges=[]),
            ],
        ),
        current_apg_node=action_node,
    )
    checkpoint = Checkpoint(
        kind="plan",
        title="Approved plan",
        content="Checkpoint created from smoke test.",
        source_node_id="plan",
        created_at_step=2,
        human_feedback='{"option":"通过并继续","text":""}',
    )

    prompt = _render_eval_review(
        state,
        action_node,
        AgentResponse(message="Checkpoint created from smoke test."),
        action_node.edges,
        checkpoints=[checkpoint],
    )

    assert "### Node Goal" in prompt
    assert "approved PRR plan already exists" in prompt
    assert "### Checkpoints" in prompt
    assert '{"option":"通过并继续","text":""}' in prompt
    assert "Human feedback:" in prompt
    assert "resolved by human reviewer" not in prompt


# ── _ai_evaluate tests ────────────────────────────────────────────


@pytest.mark.asyncio
async def test_ai_evaluate_extracts_route_from_response_data() -> None:
    """_ai_evaluate returns AgentResponse whose data is EvalReasoned with route_target."""
    action_node = Node(
        id="spread",
        type=NodeType.ACTION,
        name="Spread & Flow",
        prompt="Probe target",
        edges=[
            Edge(to="spread", condition="frontiers remain"),
            Edge(to="crystallize", condition="objective reached"),
        ],
    )
    context = IntentContext(user_intent="get the flag")
    state = SupervisorState(
        apg_context=context,
        apg_graph=SubGraph(
            name="slime",
            description="test",
            nodes=[
                Node(id="seed", type=NodeType.INTENTION, name="Seed",
                     prompt="seed", edges=[Edge(to="spread", condition="seeded")]),
                action_node,
                Node(id="crystallize", type=NodeType.RESULT, name="Crystallize",
                     prompt="finalize", edges=[]),
            ],
        ),
        current_apg_node=action_node,
    )

    calls: list[dict[str, object]] = []

    class FakeOracle:
        async def dialectics(self, **kwargs) -> AgentResponse:
            calls.append(kwargs)
            return AgentResponse(
                data=EvalReasoned(title="Summary", summary="ok", route_target="spread"),
                message="evaluation complete",
                raw_response="",
                usage={},
            )

    ctx = SimpleNamespace(
        deps=SimpleNamespace(
            request_metadata={},
            oracle=FakeOracle(),
            system_prompt=None,
            event_bus=None,
            prompt_loader=_prompt_loader(),
        ),
        state=state,
    )

    response = await EvalNode()._ai_evaluate(
        ctx,
        state,
        action_node,
        AgentResponse(message="action completed"),
        action_node.edges,
        oracle_deps=SimpleNamespace(),
        checkpoints=[],
        criteria=None,
    )

    assert isinstance(response.data, EvalReasoned)
    assert response.data.route_target == "spread"
    assert calls
    assert "system_prompt_override" not in calls[0]


@pytest.mark.asyncio
async def test_ai_evaluate_propagates_when_dialectics_raises() -> None:
    """After removing the oracle absorb + EvalNode silent recovery, any
    exception from ``oracle.dialectics()`` propagates so callers can surface
    the failure."""
    action_node = Node(
        id="act", type=NodeType.ACTION, name="Act", prompt="do",
        edges=[Edge(to="done", condition="finish")],
    )
    context = IntentContext(user_intent="test")
    state = SupervisorState(
        apg_context=context,
        apg_graph=SubGraph(
            name="g", description="t",
            nodes=[
                Node(id="start", type=NodeType.INTENTION, name="S",
                     prompt="s", edges=[Edge(to="act", condition="go")]),
                action_node,
                Node(id="done", type=NodeType.RESULT, name="D",
                     prompt="d", edges=[]),
            ],
        ),
        current_apg_node=action_node,
    )

    class FakeOracle:
        async def dialectics(self, **kwargs) -> AgentResponse:
            raise RuntimeError("stream interrupted after tool call")

    ctx = SimpleNamespace(
        deps=SimpleNamespace(
            request_metadata={},
            oracle=FakeOracle(),
            system_prompt=None,
            event_bus=None,
            prompt_loader=_prompt_loader(),
        ),
        state=state,
    )

    with pytest.raises(RuntimeError, match="stream interrupted after tool call"):
        await EvalNode()._ai_evaluate(
            ctx, state, action_node,
            AgentResponse(message="done"),
            action_node.edges,
            oracle_deps=SimpleNamespace(),
            checkpoints=[], criteria=None,
        )


@pytest.mark.asyncio
async def test_ai_evaluate_errors_on_invalid_route_target() -> None:
    """Invalid route_target in EvalReasoned raises ErrorException (no retry)."""
    action_node = Node(
        id="act", type=NodeType.ACTION, name="Act", prompt="do work",
        edges=[
            Edge(to="next", condition="continue"),
            Edge(to="done", condition="finish"),
        ],
    )
    context = IntentContext(user_intent="test")
    state = SupervisorState(
        apg_context=context,
        apg_graph=SubGraph(
            name="g", description="test",
            nodes=[
                Node(id="start", type=NodeType.INTENTION, name="S",
                     prompt="s", edges=[Edge(to="act", condition="start")]),
                action_node,
                Node(id="next", type=NodeType.ACTION, name="Next",
                     prompt="next", edges=[Edge(to="done", condition="finish")]),
                Node(id="done", type=NodeType.RESULT, name="Done",
                     prompt="d", edges=[]),
            ],
        ),
        current_apg_node=action_node,
    )

    class FakeOracle:
        async def dialectics(self, **kwargs) -> AgentResponse:
            return AgentResponse(
                data=EvalReasoned(route_target="invalid_node_name"),
                message="evaluated",
                raw_response="",
                usage={},
            )

    ctx = SimpleNamespace(
        deps=SimpleNamespace(
            request_metadata={},
            oracle=FakeOracle(),
            system_prompt=None,
            event_bus=None,
            prompt_loader=_prompt_loader(),
        ),
        state=state,
    )

    with pytest.raises(ErrorException) as exc_info:
        await EvalNode()._ai_evaluate(
            ctx, state, action_node,
            AgentResponse(message="done"),
            action_node.edges,
            oracle_deps=SimpleNamespace(),
            checkpoints=[], criteria=None,
        )

    msg = exc_info.value.message
    assert "invalid_node_name" in msg.lower() or "Invalid route_target" in msg


@pytest.mark.asyncio
async def test_ai_evaluate_errors_when_no_route_extracted() -> None:
    """Empty route_target (no EvalReasoned in data) raises ErrorException."""
    action_node = Node(
        id="act", type=NodeType.ACTION, name="Act", prompt="do",
        edges=[Edge(to="done", condition="finish")],
    )
    context = IntentContext(user_intent="test")
    state = SupervisorState(
        apg_context=context,
        apg_graph=SubGraph(
            name="g", description="t",
            nodes=[
                Node(id="start", type=NodeType.INTENTION, name="S",
                     prompt="s", edges=[Edge(to="act", condition="go")]),
                action_node,
                Node(id="done", type=NodeType.RESULT, name="D",
                     prompt="d", edges=[]),
            ],
        ),
        current_apg_node=action_node,
    )

    class FakeOracle:
        async def dialectics(self, **kwargs) -> AgentResponse:
            # No EvalReasoned — just a plain text response
            return AgentResponse(message="Looks good, approve.")

    ctx = SimpleNamespace(
        deps=SimpleNamespace(
            request_metadata={},
            oracle=FakeOracle(),
            system_prompt=None,
            event_bus=None,
            prompt_loader=_prompt_loader(),
        ),
        state=state,
    )

    with pytest.raises(ErrorException) as exc_info:
        await EvalNode()._ai_evaluate(
            ctx, state, action_node,
            AgentResponse(message="done"),
            action_node.edges,
            oracle_deps=SimpleNamespace(),
            checkpoints=[], criteria=None,
        )

    assert "invalid route_target" in exc_info.value.message.lower() or "Invalid" in exc_info.value.message
