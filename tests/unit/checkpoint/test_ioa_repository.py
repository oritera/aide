"""Tests for CheckpointIOARepository — type-safe IOA persistence."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from intent_claw.tools.checkpoint import CheckpointIOARepository
from intent_claw.ioa.models import Message, Node, Ref, SpaceInfo, SpaceNode
from intent_claw.models.checkpoint import Checkpoint
from intent_claw.store import init_global_db, reset_engines, set_global_root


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
        node_name = next((node.name for node in _nodes if node.id == node_id), "node")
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


@pytest.mark.anyio
async def test_submit_and_list(repo: CheckpointIOARepository) -> None:
    cp = _make_checkpoint(labels=["security", "plan"])
    msg_id = await repo.submit_checkpoint(cp, task_id="task-001")
    assert msg_id

    checkpoints = await repo.list_checkpoints(task_id="task-001")
    assert len(checkpoints) == 1
    result = checkpoints[0]
    assert isinstance(result, Checkpoint)
    assert result.entity_id == "eid-001"
    assert result.kind == "plan"
    assert result.title == "Review deployment plan"
    assert result.labels == ["security", "plan"]
    assert result.human_feedback == ""


@pytest.mark.anyio
async def test_list_checkpoints_ignores_handoff_messages(
    repo: CheckpointIOARepository,
) -> None:
    await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
    await repo._client.send(
        "space-001",
        {
            "title": "Build the thing",
            "message": "Build the thing",
        },
        refs=Ref(nodes=["node-target", "node-receiver"]),
        content_type="handoff",
    )

    checkpoints = await repo.list_checkpoints(task_id="task-001")

    assert [checkpoint.entity_id for checkpoint in checkpoints] == ["eid-001"]


@pytest.mark.anyio
async def test_feedback_merged(repo: CheckpointIOARepository) -> None:
    await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
    await repo.add_feedback("eid-001", "Looks good!", task_id="task-001")

    checkpoints = await repo.list_checkpoints(task_id="task-001")
    assert len(checkpoints) == 1
    assert checkpoints[0].human_feedback == "Looks good!"


@pytest.mark.anyio
async def test_multiple_checkpoints(repo: CheckpointIOARepository) -> None:
    await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
    await repo.submit_checkpoint(
        _make_checkpoint(entity_id="eid-002", title="Second"), task_id="task-001"
    )

    checkpoints = await repo.list_checkpoints(task_id="task-001")
    assert len(checkpoints) == 2
    assert checkpoints[0].entity_id == "eid-001"
    assert checkpoints[1].entity_id == "eid-002"


@pytest.mark.anyio
async def test_feedback_targets_correct_checkpoint(
    repo: CheckpointIOARepository,
) -> None:
    await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
    await repo.submit_checkpoint(
        _make_checkpoint(entity_id="eid-002"), task_id="task-001"
    )
    await repo.add_feedback("eid-002", "Fix this", task_id="task-001")

    checkpoints = await repo.list_checkpoints(task_id="task-001")
    assert checkpoints[0].human_feedback == ""
    assert checkpoints[1].human_feedback == "Fix this"


@pytest.mark.anyio
async def test_space_cached(repo: CheckpointIOARepository) -> None:
    await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
    await repo.submit_checkpoint(
        _make_checkpoint(entity_id="eid-002"), task_id="task-001"
    )
    assert repo._client.space.await_count == 1


@pytest.mark.anyio
async def test_checkpoint_ioa_payload_uses_workspace_space_and_task_node(
    repo: CheckpointIOARepository,
) -> None:
    cp = _make_checkpoint(execution_id="exec-123", labels=["security", "plan"])
    await repo.submit_checkpoint(cp, task_id="task-001")

    send_call = repo._client.send.call_args
    content = send_call[0][1]
    assert content == {
        "id": "eid-001",
        "kind": "plan",
        "title": "Review deployment plan",
        "content": "Steps: 1, 2, 3",
        "options": ["Approve", "Reject"],
    }
    assert send_call.kwargs == {"content_type": "checkpoint", "meta": {"labels": ["security", "plan"]}}
    from intent_claw.tools import checkpoint as checkpoint_mod

    checkpoint_mod.ensure_task_ioa_node.assert_awaited_once_with(
        "http://ioa.test",
        "test-ak",
        "test-ws",
        "task-001",
    )
    repo._client.space.assert_awaited_once_with(
        "aide.workspace.test-ws",
        "Workspace message space for test-ws",
        tags=["aide", "workspace:test-ws", "workspace"],
    )


@pytest.mark.anyio
async def test_checkpoint_does_not_cross_reference_handoff_space(
    repo: CheckpointIOARepository,
) -> None:
    await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")

    send_call = repo._client.send.call_args
    assert "refs" not in send_call.kwargs


@pytest.mark.anyio
async def test_checkpoint_can_reference_parent_message(
    repo: CheckpointIOARepository,
) -> None:
    await repo.submit_checkpoint(
        _make_checkpoint(),
        task_id="task-001",
        parent_message_id="msg-parent",
    )

    send_call = repo._client.send.call_args
    assert send_call.kwargs["refs"].messages == ["msg-parent"]


@pytest.mark.anyio
async def test_feedback_ioa_payload_uses_workspace_space(
    repo: CheckpointIOARepository,
) -> None:
    await repo.submit_checkpoint(_make_checkpoint(), task_id="task-001")
    await repo.add_feedback("eid-001", "Looks good", task_id="task-001", option="Approve")

    send_call = repo._client.send.call_args
    assert send_call[0][1] == {
        "feedback": "Looks good",
        "option": "Approve",
        "actor": {
            "type": "human",
            "id": "node-002",
            "name": "aide.human.test-ws",
        },
    }
    assert send_call.kwargs["refs"].messages == ["msg-001"]
    assert repo._client.node_id == "node-002"
    from intent_claw.tools import checkpoint as checkpoint_mod

    checkpoint_mod.ensure_workspace_human_ioa_node.assert_awaited_once_with(
        "http://ioa.test",
        "test-ak",
        "test-ws",
    )


@pytest.mark.anyio
async def test_empty_task_id_requires_task_context(
    monkeypatch, repo: CheckpointIOARepository
) -> None:
    monkeypatch.setattr("intent_claw.tools.checkpoint.get_task_id", lambda: "")
    with pytest.raises(RuntimeError, match="requires task context"):
        await repo.submit_checkpoint(_make_checkpoint(), task_id="")
