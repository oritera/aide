from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from intent_core.models.agent import AgentResponse
from intent_core.models.checkpoint_resume import CheckpointResume
from intent_core.models.edge import Edge
from intent_core.models.graph import SubGraph
from intent_core.models.intent import IntentInput
from intent_core.models.node import Node, NodeType
from intent_core.runtime.event import EventBus
from intent_core.runtime.executor import GraphRunner
from intent_core.runtime.nodes import EvalNode, RunNode
from intent_core.tracing.models import EventRecord
from intent_claw.session.manager import SessionManager


def _make_graph() -> SubGraph:
    start = Node(
        id="start",
        type=NodeType.INTENTION,
        name="Start",
        prompt="Begin.",
        edges=[Edge(to="run_action", condition="ready")],
    )
    run_action = Node(
        id="run_action",
        type=NodeType.ACTION,
        name="Run Action",
        prompt="Do work.",
        edges=[Edge(to="finish", condition="done")],
    )
    finish = Node(
        id="finish",
        type=NodeType.RESULT,
        name="Finish",
        prompt="Return result.",
    )
    return SubGraph(
        name="resume_graph",
        description="resume test",
        nodes=[start, run_action, finish],
    )


@pytest.mark.asyncio
async def test_resume_loads_pending_checkpoint_into_eval_state(tmp_path: Path) -> None:
    session_id = "task:resume-check"
    sessions = SessionManager(tmp_path)
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="CheckpointSubmittedEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:00+00:00",
            data={
                "checkpoint": {
                    "report_type": "review",
                    "kind": "review",
                    "title": "Resume Review",
                    "content": "checkpoint content",
                    "source_node_id": "run_action",
                    "created_at_step": 2,
                    "human_feedback": "",
                    "entity_id": "hitl:exec-1:run_action:review:1",
                    "execution_id": "exec-1",
                },
            },
        ),
    )
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="ExecutionResultEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:01+00:00",
            data={
                "success": False,
                "message": None,
                "final_block": None,
                "context": {
                    "outputs": {},
                    "heap": {"marker": "resume"},
                    "user_intent": "resume original intent",
                    "world_rule": None,
                },
                "execution_path": ["start", "run_action"],
                "node_responses": {
                    "start": AgentResponse(
                        message="Proceeding to run_action.",
                    ).model_dump(mode="json"),
                    "run_action": AgentResponse(
                        message="action output",
                    ).model_dump(mode="json"),
                },
                "session_id": session_id,
                "context_file": "None",
            },
        ),
    )

    executor = GraphRunner(
        graph=_make_graph(),
        agent=MagicMock(),
        event_bus=EventBus(),
        request_metadata={
            "session_id": session_id,
            "hitl_resolution": {
                "entity_id": "hitl:exec-1:run_action:review:1",
                "report_type": "review",
                "title": "Resume Review",
                "content": "checkpoint content",
            },
        },
        session_manager=sessions,
    )

    state = await executor._load_state(IntentInput(user_intent="ignored", params={}))

    assert state is not None
    assert state.current_apg_node.id == "run_action"
    assert state.current_step == 2
    assert state.apg_context.user_intent == "resume original intent"
    assert state.apg_context.heap == {"marker": "resume"}
    assert state.last_result() is not None
    assert state.last_result().message == "action output"
    assert executor._has_pending_checkpoint is True
    assert isinstance(executor._supervisor_start_node(state), EvalNode)
    assert state.apg_context.consume_pause() == "Awaiting HITL feedback for 1 checkpoint(s)"
    # Checkpoints should be in the mailbox, not in metadata
    checkpoints = state.apg_context.take_list("checkpoints")
    assert len(checkpoints) == 1


@pytest.mark.asyncio
async def test_resume_keeps_empty_original_intent_when_pending_checkpoint_exists(tmp_path: Path) -> None:
    session_id = "task:resume-empty-intent"
    sessions = SessionManager(tmp_path)
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="CheckpointSubmittedEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:00+00:00",
            data={
                "checkpoint": {
                    "report_type": "review",
                    "kind": "review",
                    "title": "Resume Review",
                    "content": "checkpoint content",
                    "source_node_id": "run_action",
                    "created_at_step": 2,
                    "human_feedback": "",
                    "entity_id": "hitl:exec-1:run_action:review:1",
                    "execution_id": "exec-1",
                },
            },
        ),
    )
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="ExecutionResultEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:01+00:00",
            data={
                "success": False,
                "message": None,
                "final_block": None,
                "context": {
                    "outputs": {},
                    "heap": {},
                    "user_intent": "",
                    "world_rule": None,
                },
                "execution_path": ["start", "run_action"],
                "node_responses": {},
                "session_id": session_id,
                "context_file": "None",
            },
        ),
    )

    executor = GraphRunner(
        graph=_make_graph(),
        agent=MagicMock(),
        event_bus=EventBus(),
        request_metadata={"session_id": session_id},
        session_manager=sessions,
    )

    state = await executor._load_state(
        IntentInput(
            user_intent='{"option_id":"approve","intent":"approve","text":""}',
            params={},
        )
    )

    assert state is not None
    assert state.apg_context.user_intent == ""


@pytest.mark.asyncio
async def test_resolved_checkpoint_approve_resumes_at_eval_gate(tmp_path: Path) -> None:
    session_id = "task:resume-resolved-checkpoint"
    entity_id = "hitl:exec-1:run_action:review:1"
    sessions = SessionManager(tmp_path)
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="CheckpointSubmittedEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:00+00:00",
            data={
                "checkpoint": {
                    "kind": "review",
                    "title": "Resume Review",
                    "content": "checkpoint content",
                    "source_node_id": "run_action",
                    "created_at_step": 2,
                    "human_feedback": "",
                    "entity_id": entity_id,
                    "execution_id": "exec-1",
                },
            },
        ),
    )
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="CheckpointFeedbackEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:01+00:00",
            data={
                "entity_id": entity_id,
                "reviewer": "human",
                "feedback": "approved",
                "source_node_id": "run_action",
                "execution_id": "exec-1",
            },
        ),
    )
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="ExecutionResultEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:02+00:00",
            data={
                "success": False,
                "message": None,
                "final_block": None,
                "context": {
                    "outputs": {},
                    "heap": {},
                    "user_intent": "original intent",
                    "world_rule": None,
                },
                "execution_path": ["start", "run_action"],
                "node_responses": {
                    "run_action": AgentResponse(message="action output").model_dump(mode="json"),
                },
                "session_id": session_id,
                "context_file": "None",
            },
        ),
    )

    plain_executor = GraphRunner(
        graph=_make_graph(),
        agent=MagicMock(),
        event_bus=EventBus(),
        request_metadata={"session_id": session_id},
        session_manager=sessions,
    )
    assert await plain_executor._load_state(IntentInput(user_intent="plain chat", params={})) is None

    reply_executor = GraphRunner(
        graph=_make_graph(),
        agent=MagicMock(),
        event_bus=EventBus(),
        request_metadata={"session_id": session_id},
        session_manager=sessions,
        checkpoint_resume=CheckpointResume(entity_id=entity_id, decision="approve"),
    )
    state = await reply_executor._load_state(IntentInput(user_intent="approved", params={}))

    assert state is not None
    assert state.current_apg_node.id == "run_action"
    checkpoints = state.apg_context.take_list("checkpoints")
    assert len(checkpoints) == 1
    assert checkpoints[0].human_feedback == "approved"
    assert reply_executor._has_pending_checkpoint is False
    assert isinstance(reply_executor._supervisor_start_node(state), EvalNode)


@pytest.mark.asyncio
async def test_resolved_checkpoint_revise_returns_to_action_context(tmp_path: Path) -> None:
    session_id = "task:resume-revise-checkpoint"
    entity_id = "hitl:exec-1:run_action:review:1"
    sessions = SessionManager(tmp_path)
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="CheckpointSubmittedEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:00+00:00",
            data={
                "checkpoint": {
                    "kind": "review",
                    "title": "Resume Review",
                    "content": "checkpoint content",
                    "source_node_id": "run_action",
                    "created_at_step": 2,
                    "human_feedback": "",
                    "entity_id": entity_id,
                    "execution_id": "exec-1",
                },
            },
        ),
    )
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="CheckpointFeedbackEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:01+00:00",
            data={
                "entity_id": entity_id,
                "reviewer": "human",
                "feedback": "change the plan",
                "source_node_id": "run_action",
                "execution_id": "exec-1",
                "decision": "revise",
            },
        ),
    )
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="ExecutionResultEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:02+00:00",
            data={
                "success": False,
                "message": None,
                "final_block": None,
                "context": {
                    "outputs": {},
                    "heap": {},
                    "user_intent": "original intent",
                    "world_rule": None,
                },
                "execution_path": ["start", "run_action"],
                "node_responses": {
                    "run_action": AgentResponse(message="action output").model_dump(mode="json"),
                },
                "session_id": session_id,
                "context_file": "None",
            },
        ),
    )

    executor = GraphRunner(
        graph=_make_graph(),
        agent=MagicMock(),
        event_bus=EventBus(),
        request_metadata={"session_id": session_id},
        session_manager=sessions,
        checkpoint_resume=CheckpointResume(entity_id=entity_id, decision="revise"),
    )
    state = await executor._load_state(IntentInput(user_intent="change the plan", params={}))

    assert state is not None
    assert state.current_apg_node.id == "run_action"
    assert executor._has_pending_checkpoint is False
    assert isinstance(executor._supervisor_start_node(state), RunNode)


@pytest.mark.asyncio
async def test_resume_uses_session_events_not_task_forum_state(tmp_path: Path) -> None:
    session_id = "task:resume-session-scoped"
    entity_id = "hitl:exec-1:run_action:review:1"
    sessions = SessionManager(tmp_path)
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="CheckpointSubmittedEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:00+00:00",
            data={
                "checkpoint": {
                    "kind": "review",
                    "title": "Run Review",
                    "content": "run checkpoint",
                    "source_node_id": "run_action",
                    "created_at_step": 2,
                    "human_feedback": "",
                    "entity_id": entity_id,
                    "execution_id": "exec-1",
                },
            },
        ),
    )
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="CheckpointFeedbackEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:01+00:00",
            data={
                "entity_id": entity_id,
                "reviewer": "human",
                "feedback": "approved",
                "source_node_id": "run_action",
                "execution_id": "exec-1",
            },
        ),
    )
    sessions.append_event(
        session_id,
        EventRecord(
            event_type="ExecutionResultEvent",
            session_id=session_id,
            timestamp="2026-04-02T12:00:02+00:00",
            data={
                "success": False,
                "message": None,
                "final_block": None,
                "context": {
                    "outputs": {},
                    "heap": {},
                    "user_intent": "",
                    "world_rule": None,
                },
                "execution_path": ["start", "run_action"],
                "node_responses": {
                    "run_action": AgentResponse(message="waiting").model_dump(mode="json"),
                },
                "session_id": session_id,
                "context_file": "None",
            },
        ),
    )
    sessions.append_event(
        "task:other-session",
        EventRecord(
            event_type="CheckpointSubmittedEvent",
            session_id="task:other-session",
            timestamp="2026-04-02T12:00:03+00:00",
            data={
                "checkpoint": {
                    "kind": "review",
                    "title": "Unrelated pending review",
                    "content": "other checkpoint",
                    "source_node_id": "run_action",
                    "created_at_step": 2,
                    "human_feedback": "",
                    "entity_id": "hitl:exec-other:run_action:review:1",
                    "execution_id": "exec-other",
                },
            },
        ),
    )
    executor = GraphRunner(
        graph=_make_graph(),
        agent=MagicMock(),
        event_bus=EventBus(),
        request_metadata={
            "session_id": session_id,
        },
        session_manager=sessions,
        checkpoint_resume=CheckpointResume(
            entity_id=entity_id,
            decision="approve",
        ),
    )

    state = await executor._load_state(IntentInput(user_intent="approved", params={}))

    assert state is not None
    assert state.current_apg_node.id == "run_action"
    assert executor._has_pending_checkpoint is False
    assert isinstance(executor._supervisor_start_node(state), EvalNode)
    assert state.apg_context.consume_pause() is None
    checkpoints = state.apg_context.take_list("checkpoints")
    assert len(checkpoints) == 1
    assert checkpoints[0].entity_id == entity_id
    assert checkpoints[0].human_feedback == "approved"

