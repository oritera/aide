"""Tests for checkpoint feedback protocol correctness.

Verifies that CheckpointResume decision semantics and
CheckpointIOARepository.add_feedback IOA payload integrity
are correct.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import ValidationError

from intent_core.models.checkpoint import Checkpoint
from intent_claw.ioa.models import Message, Node, Ref, SpaceInfo, SpaceNode
from intent_claw.models.checkpoint import Checkpoint
from intent_claw.store import init_global_db, reset_engines, set_global_root
from intent_claw.tools.checkpoint import CheckpointIOARepository


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_checkpoint(**overrides) -> Checkpoint:
    defaults = {
        "entity_id": "eid-001",
        "kind": "plan",
        "title": "Review deployment plan",
        "content": "Steps: 1, 2, 3",
        "options": ["Approve", "Reject"],
        "source_node_id": "action-node-1",
        "execution_id": "exec-abc",
        "created_at_step": 2,
    }
    defaults.update(overrides)
    return Checkpoint(**defaults)


def _make_mock_client() -> MagicMock:
    """Build a mock IOAClient with realistic in-memory behaviour."""
    client = MagicMock()
    client.node_id = None
    client.token = None
    client.close = AsyncMock()
    _msg_counter = [0]
    _messages: list[Message] = []
    _nodes: list[Node] = []

    async def _register_node(name, meta=None):
        for node in _nodes:
            if node.name == name:
                return node
        node = Node(id=f"node-{len(_nodes) + 1:03d}", name=name, meta=meta or {})
        _nodes.append(node)
        return node

    async def _list_nodes():
        return list(_nodes)

    async def _get_node(node_id):
        for node in _nodes:
            if node.id == node_id:
                return node
        raise ValueError("node not found")

    async def _space(name, description, *, tags=None):
        node_id = client.node_id or "node-001"
        node_name = next((n.name for n in _nodes if n.id == node_id), "node")
        return SpaceInfo(
            id="space-001",
            name=name,
            tags=list(tags or []),
            nodes=[SpaceNode(id=node_id, name=node_name, description=description)],
            message_count=0,
        )

    async def _send(space_id, content, refs=None, *, content_type="", meta=None, content_schema=None):
        _msg_counter[0] += 1
        msg = Message(
            id=f"msg-{_msg_counter[0]:03d}",
            sender=client.node_id or "node-001",
            content_type=content_type,
            content=content,
            refs=refs or Ref(),
            meta=meta or {},
        )
        _messages.append(msg)
        return msg

    async def _read(space_id, message_id=None, *, after=None, limit=None, all=False):
        return list(_messages)

    client.register_node = AsyncMock(side_effect=_register_node)
    client.get_or_register_node = AsyncMock(side_effect=_register_node)
    client.get_node = AsyncMock(side_effect=_get_node)
    client.list_nodes = AsyncMock(side_effect=_list_nodes)
    client.space = AsyncMock(side_effect=_space)
    client.send = AsyncMock(side_effect=_send)
    client.read = AsyncMock(side_effect=_read)

    def _set_identity(node_id: str, token: str) -> None:
        client.node_id = node_id
        client.token = token

    client.set_identity = MagicMock(side_effect=_set_identity)
    return client


@pytest.fixture
def repo(tmp_path, monkeypatch: pytest.MonkeyPatch) -> CheckpointIOARepository:
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    monkeypatch.setattr(
        "intent_claw.tools.checkpoint.ensure_task_ioa_node",
        AsyncMock(return_value=("node-001", "tok-task")),
    )
    monkeypatch.setattr(
        "intent_claw.tools.checkpoint.ensure_workspace_human_ioa_node",
        AsyncMock(return_value=("node-002", "tok-human")),
    )
    monkeypatch.setattr(
        "intent_claw.tools.checkpoint.ensure_workspace_ioa_node",
        AsyncMock(return_value=("node-004", "tok-checkpoint")),
    )
    r = CheckpointIOARepository(
        "http://ioa.test",
        "test-ws",
        client=_make_mock_client(),
        access_key="test-ak",
    )
    try:
        yield r
    finally:
        reset_engines()


# ---------------------------------------------------------------------------
# Checkpoint.resume_decision tests (merged from CheckpointResume)
# ---------------------------------------------------------------------------


class TestCheckpointResumeDecision:
    """Tests for resume_decision on the unified Checkpoint model."""

    def test_resume_decision_approve(self) -> None:
        cp = Checkpoint(entity_id="cp-1", resume_decision="approve")
        assert cp.entity_id == "cp-1"
        assert cp.resume_decision == "approve"

    def test_resume_decision_revise(self) -> None:
        cp = Checkpoint(entity_id="cp-2", resume_decision="revise")
        assert cp.resume_decision == "revise"

    def test_resume_decision_default_none(self) -> None:
        """Not yet reviewed → None."""
        cp = Checkpoint(entity_id="cp-3")
        assert cp.resume_decision is None

    def test_resume_decision_invalid_value(self) -> None:
        with pytest.raises(ValidationError):
            Checkpoint(entity_id="cp-4", resume_decision="reject")  # type: ignore[arg-type]

    def test_decision_alias_on_input(self) -> None:
        """AliasChoices allows 'decision' as input key."""
        cp = Checkpoint.model_validate({"entity_id": "cp-5", "decision": "revise"})
        assert cp.resume_decision == "revise"

    def test_decision_property_getter(self) -> None:
        """Backward-compat .decision property reads resume_decision."""
        cp = Checkpoint(entity_id="cp-6", resume_decision="approve")
        assert cp.decision == "approve"

    def test_resume_decision_serialization(self) -> None:
        original = Checkpoint(entity_id="cp-7", resume_decision="revise", title="Plan")
        data = original.model_dump(mode="json")
        restored = Checkpoint.model_validate(data)
        assert restored.entity_id == "cp-7"
        assert restored.resume_decision == "revise"
        assert restored.title == "Plan"


# ---------------------------------------------------------------------------
# Repository feedback IOA payload tests
# ---------------------------------------------------------------------------


class TestAddFeedbackProtocol:
    """Tests for CheckpointIOARepository.add_feedback IOA payload integrity."""

    @pytest.mark.anyio
    async def test_add_feedback_sends_to_ioa(
        self, repo: CheckpointIOARepository
    ) -> None:
        """add_feedback creates an IOA message with correct feedback payload."""
        # First submit a checkpoint so there's something to give feedback on
        await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")

        msg_id = await repo.add_feedback(
            "eid-001", "Looks good!", task_id="task-001"
        )

        assert msg_id is not None
        assert msg_id.startswith("msg-")

        # Verify the feedback IOA message content
        send_calls = repo._client.send.call_args_list
        # Last send call is the feedback
        feedback_call = send_calls[-1]
        content = feedback_call[0][1]
        assert "type" not in content
        assert content["feedback"] == "Looks good!"
        assert content["actor"] == {
            "type": "human",
            "id": "node-002",
            "name": "aide.human.test-ws",
        }
        assert feedback_call[0][0] == "space-001"
        assert repo._client.node_id == "node-002"

    @pytest.mark.anyio
    async def test_add_feedback_refs_checkpoint_message(
        self, repo: CheckpointIOARepository
    ) -> None:
        """Feedback message refs.messages includes the checkpoint message ID."""
        checkpoint_msg_id = await repo.submit_checkpoint(
            _make_checkpoint(), task_id="task-001"
        )

        await repo.add_feedback("eid-001", "Please revise", task_id="task-001")

        send_calls = repo._client.send.call_args_list
        feedback_call = send_calls[-1]
        # refs can be a positional arg or keyword
        refs = feedback_call.kwargs.get("refs")
        if refs is None and len(feedback_call.args) > 2:
            refs = feedback_call.args[2]
        assert refs is not None
        assert checkpoint_msg_id in refs.messages

    @pytest.mark.anyio
    async def test_add_feedback_empty_feedback_string(
        self, repo: CheckpointIOARepository
    ) -> None:
        """Empty feedback string is still sent as a valid IOA message."""
        await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
        msg_id = await repo.add_feedback("eid-001", "", task_id="task-001")

        assert msg_id is not None
        send_calls = repo._client.send.call_args_list
        feedback_call = send_calls[-1]
        content = feedback_call[0][1]
        assert "type" not in content
        assert content.get("feedback", "") == ""
        assert content["actor"] == {
            "type": "human",
            "id": "node-002",
            "name": "aide.human.test-ws",
        }

    @pytest.mark.anyio
    async def test_add_feedback_returns_message_id(
        self, repo: CheckpointIOARepository
    ) -> None:
        """add_feedback returns the IOA message ID of the feedback."""
        await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
        msg_id = await repo.add_feedback(
            "eid-001", "Feedback text", task_id="task-001"
        )

        assert isinstance(msg_id, str)
        assert msg_id != ""

    @pytest.mark.anyio
    async def test_add_feedback_for_nonexistent_checkpoint(
        self, repo: CheckpointIOARepository
    ) -> None:
        """Feedback for a checkpoint not in the message cache still sends (no refs)."""
        # Submit checkpoint for eid-001 but give feedback for eid-999 (not submitted)
        await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
        msg_id = await repo.add_feedback(
            "eid-999", "Feedback for unknown", task_id="task-001"
        )

        assert msg_id is not None
        # The feedback should still be sent, just without message refs
        send_calls = repo._client.send.call_args_list
        feedback_call = send_calls[-1]
        content = feedback_call[0][1]
        assert "type" not in content
        assert "actor" in content
