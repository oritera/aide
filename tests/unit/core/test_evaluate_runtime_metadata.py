from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from intent_core.models.agent import AgentResponse
from intent_core.runtime.event import EventBus
from intent_claw.models.execution import ExecutionRequest

# evaluate_modes now lives in graph.metadata, not request.metadata.
# These tests verify the within-execution metadata mechanism still works.


def _mock_executor() -> MagicMock:
    ex = MagicMock()
    ex.run = MagicMock()
    ex.disconnect = MagicMock()
    return ex


def _make_agent_loop(tmp_path: Path):
    from intent_claw.session import identity as session_identity

    if not hasattr(session_identity, "conversation_key"):
        session_identity.conversation_key = (
            lambda channel, session_id: f"{channel}:{session_id}"
        )

    from intent_core.config.manager import AideConfig
    from intent_claw.agent.loop import AgentLoop

    ws = tmp_path
    (ws / "memory").mkdir(exist_ok=True)
    (ws / ".aide" / "sessions").mkdir(parents=True, exist_ok=True)

    config = AideConfig(claw={"workspace": str(ws)})
    return AgentLoop(
        config=config,
        executor=_mock_executor(),
        workspace=ws,
        event_bus=EventBus(),
    )


@pytest.mark.anyio
async def test_run_with_request_context_shares_live_request_metadata(
    tmp_path: Path,
) -> None:
    from intent_claw.context import _current_request

    loop = _make_agent_loop(tmp_path)
    request = ExecutionRequest(
        source="task:test",
        ingress_kind="channel",
        channel="task",
        session_id="metadata-alias",
        content="run",
        metadata={"trigger": "manual"},
    )

    async def _coro() -> AgentResponse:
        request.metadata["evaluate_modes"] = {"run_action": "autoapprove"}
        ctx = _current_request.get()
        assert ctx is not None
        assert ctx.metadata is request.metadata
        assert ctx.metadata["evaluate_modes"] == {"run_action": "autoapprove"}
        return AgentResponse(message="ok")

    result = await loop._run_with_request_context(request, _coro())
    assert result.message == "ok"


@pytest.mark.anyio
async def test_run_with_request_context_persists_early_failure(tmp_path: Path) -> None:
    from intent_core.models.event import ExecutionCompleteEvent

    loop = _make_agent_loop(tmp_path)
    recorded: list[tuple[str, object]] = []
    loop._append_session_event = lambda session_id, event: recorded.append(
        (session_id, event)
    )
    request = ExecutionRequest(
        source="task:test",
        ingress_kind="channel",
        channel="task",
        session_id="missing-pattern",
        content="run",
    )

    async def _coro() -> AgentResponse:
        raise ValueError("Pattern 'missing' not found")

    with pytest.raises(ValueError, match="Pattern 'missing' not found"):
        await loop._run_with_request_context(request, _coro())

    assert len(recorded) == 1
    session_id, event = recorded[0]
    assert session_id == "missing-pattern"
    assert isinstance(event, ExecutionCompleteEvent)
    assert event.status == "failed"
    assert event.success is False
    assert event.error_message == "Pattern 'missing' not found"


@pytest.mark.anyio
async def test_run_with_request_context_persists_wrapped_failure(
    tmp_path: Path,
) -> None:
    from intent_core.models.event import ExecutionCompleteEvent

    loop = _make_agent_loop(tmp_path)
    recorded: list[tuple[str, object]] = []
    loop._append_session_event = lambda session_id, event: recorded.append(
        (session_id, event)
    )
    request = ExecutionRequest(
        channel="task",
        session_id="invalid-pattern",
        content="run",
    )

    async def _coro() -> AgentResponse:
        return AgentResponse(data={}, error="pattern validation failed")

    result = await loop._run_with_request_context(request, _coro())

    assert result.error == "pattern validation failed"
    assert len(recorded) == 1
    session_id, event = recorded[0]
    assert session_id == "invalid-pattern"
    assert isinstance(event, ExecutionCompleteEvent)
    assert event.status == "failed"
    assert event.success is False
    assert event.error_message == "pattern validation failed"


@pytest.mark.anyio
async def test_checkpoint_impl_appends_to_mailbox() -> None:
    from resources.tools.checkpoint.checkpoint import submit_checkpoint
    from intent_core.runtime.context import IntentContext

    apg_ctx = IntentContext()
    with (
        patch(
            "intent_claw.tools.checkpoint.get_current_node_type",
            return_value=None,
        ),
        patch(
            "intent_claw.tools.checkpoint.get_current_node_id",
            return_value="run_action",
        ),
        patch(
            "intent_claw.tools.checkpoint.get_current_node_name",
            return_value="Run Action",
        ),
        patch(
            "intent_claw.tools.checkpoint.get_apg_context",
            return_value=apg_ctx,
        ),
    ):
        result = await submit_checkpoint(
            kind="review", title="Coverage", content="body"
        )

    assert result == "Checkpoint 'Coverage' submitted. Continue working."
    checkpoints = apg_ctx.take_list("checkpoints")
    assert len(checkpoints) == 1
    assert checkpoints[0].kind == "review"
    assert checkpoints[0].source_node_id == "run_action"
    assert checkpoints[0].entity_id.startswith("hitl:")


@pytest.mark.anyio
async def test_checkpoint_impl_ignores_result_node() -> None:
    from resources.tools.checkpoint.checkpoint import submit_checkpoint
    from intent_core.models.node import NodeType
    from intent_core.runtime.context import IntentContext

    apg_ctx = IntentContext()
    with (
        patch(
            "intent_claw.tools.checkpoint.get_current_node_type",
            return_value=NodeType.RESULT,
        ),
        patch(
            "intent_claw.tools.checkpoint.get_current_node_id",
            return_value="done",
        ),
        patch(
            "intent_claw.tools.checkpoint.get_apg_context",
            return_value=apg_ctx,
        ),
    ):
        result = await submit_checkpoint(kind="review", title="Done", content="body")

    assert result == (
        "Checkpoint ignored: result nodes cannot open new checkpoints. "
        "Produce the final answer instead."
    )
    assert apg_ctx.take_list("checkpoints") == []


def test_take_checkpoints_pops_from_mailbox() -> None:
    """_take_checkpoints uses take_list() — key is consumed on read."""
    from intent_claw.models.checkpoint import Checkpoint
    from intent_core.runtime.state import SupervisorState
    from intent_core.runtime.context import IntentContext

    checkpoint = Checkpoint(
        kind="review",
        title="Coverage",
        content="body",
        source_node_id="run_action",
        created_at_step=1,
    )
    apg_ctx = IntentContext()
    apg_ctx.append("checkpoints", checkpoint)

    # Use SimpleNamespace to avoid Pydantic init issues
    state = SimpleNamespace(apg_context=apg_ctx)
    # Call the unbound method directly
    pending = SupervisorState._take_checkpoints(state)

    assert len(pending) == 1
    assert pending[0].kind == "review"
    assert apg_ctx.take_list("checkpoints") == []  # consumed


def test_take_checkpoints_returns_empty_when_absent() -> None:
    from intent_core.runtime.state import SupervisorState
    from intent_core.runtime.context import IntentContext

    state = SimpleNamespace(apg_context=IntentContext())
    assert SupervisorState._take_checkpoints(state) == []


def test_take_checkpoints_returns_valid_models() -> None:
    """Verify _take_checkpoints returns properly deserialized Checkpoint objects."""
    from intent_claw.models.checkpoint import Checkpoint
    from intent_core.runtime.state import SupervisorState
    from intent_core.runtime.context import IntentContext

    checkpoint = Checkpoint(
        kind="review",
        title="Coverage",
        content="checkpoint body",
        source_node_id="run_action",
        created_at_step=1,
    )
    apg_ctx = IntentContext()
    apg_ctx.append("checkpoints", checkpoint)

    state_mock = SimpleNamespace(apg_context=apg_ctx)
    pending = SupervisorState._take_checkpoints(state_mock)

    assert len(pending) == 1
    assert pending[0].title == "Coverage"
    assert pending[0].kind == "review"
    assert apg_ctx.take_list("checkpoints") == []  # consumed
