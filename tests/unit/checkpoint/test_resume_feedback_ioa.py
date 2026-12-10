from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from intent_config import AideConfig
from intent_claw.agent.loop import AgentLoop
from intent_claw.models.checkpoint import Checkpoint
from intent_claw.models.execution import ExecutionRequest
from intent_core.models.checkpoint import Checkpoint as CheckpointModel


class _EventBus:
    def __init__(self) -> None:
        self.events: list[object] = []

    def publish(self, event: object) -> None:
        self.events.append(event)


@pytest.mark.anyio
async def test_resume_feedback_records_session_event_without_ioa_write() -> None:
    loop = AgentLoop.__new__(AgentLoop)
    loop.config = AideConfig(claw={"ioa": {"base_url": "http://ioa.example"}})
    loop.workspace_name = "aide"
    loop.workspace = Path("D:/workspace/aide")
    loop.event_bus = _EventBus()
    loop._context_bus = None
    append_event = Mock()
    loop.sessions = SimpleNamespace(
        load=lambda session_id: SimpleNamespace(
            checkpoints=[
                Checkpoint(
                    entity_id="cp-1",
                    title="Plan",
                    source_node_id="plan-node",
                ),
            ],
        ),
        append_event=append_event,
    )

    request = ExecutionRequest(
        source="api",
        channel="task",
        session_id="Task Smoke:abcd1234",
        content="Selected option: Approve",
        task_id="task-1",
        checkpoint_resume=CheckpointModel(entity_id="cp-1", resume_decision="approve"),
        metadata={},
    )

    await loop._publish_resume_resolved(request)

    assert len(loop.event_bus.events) == 1
    assert loop.event_bus.events[0].entity_id == "cp-1"
    append_event.assert_called_once()
    session_id, record = append_event.call_args.args
    assert session_id == "Task Smoke:abcd1234"
    assert record.event_type == "CheckpointFeedbackEvent"
    assert record.data["entity_id"] == "cp-1"
    assert record.data["feedback"] == "Selected option: Approve"
    assert record.data["decision"] == "approve"
