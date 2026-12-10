from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from intent_claw.ioa.models import Message, Node, Ref, SpaceInfo, SpaceNode
from intent_claw.models.ioa_context import IOARequestContext
from intent_claw.models.runtime import RequestContext
from intent_claw.store import init_global_db, reset_engines, set_global_root
from intent_claw.tools.context import ToolContext, _current_ioa_client


class FakeIOAClient:
    def __init__(self) -> None:
        self.base_url = "http://ioa.test"
        self.node_id: str | None = None
        self.token: str | None = None
        self.access_key: str | None = "test-ak"
        self.nodes: list[Node] = []
        self.spaces: dict[str, SpaceInfo] = {}
        self.messages: dict[str, list[Message]] = {}
        self.schemas: dict[str, dict[str, Any]] = {}

    async def get_or_register_node(
        self, name: str, meta: dict[str, Any] | None = None
    ) -> Node:
        for node in self.nodes:
            if node.name == name:
                return node
        node = Node(id=f"node-{len(self.nodes) + 1}", name=name, meta=meta or {})
        self.nodes.append(node)
        return node

    async def list_nodes(self) -> list[Node]:
        return list(self.nodes)

    async def get_node(self, node_id: str) -> Node:
        for node in self.nodes:
            if node.id == node_id:
                return node
        raise ValueError("node not found")

    async def space(
        self, name: str, description: str, *, tags: list[str] | None = None
    ) -> SpaceInfo:
        space = self.spaces.get(name)
        node = next((item for item in self.nodes if item.id == self.node_id), None)
        if space is None:
            space = SpaceInfo(
                id=f"space-{len(self.spaces) + 1}",
                name=name,
                tags=tags or [],
                nodes=[],
                message_count=0,
            )
            self.spaces[name] = space
            self.messages[space.id] = []
        elif tags:
            for tag in tags:
                if tag not in space.tags:
                    space.tags.append(tag)
        if node is not None and not any(item.id == node.id for item in space.nodes):
            space.nodes.append(
                SpaceNode(id=node.id, name=node.name, description=description)
            )
        return space

    async def send(
        self,
        space_id: str,
        content: dict[str, Any],
        refs: Ref | None = None,
        *,
        content_type: str = "",
        meta: dict[str, Any] | None = None,
        content_schema: dict[str, Any] | None = None,
    ) -> Message:
        if content_schema is not None:
            self.schemas[space_id] = content_schema
        msg = Message(
            id=f"msg-{sum(len(items) for items in self.messages.values()) + 1}",
            sender=self.node_id or "",
            content_type=content_type,
            content=content,
            refs=refs or Ref(),
            meta=meta or {},
        )
        self.messages.setdefault(space_id, []).append(msg)
        return msg

    async def read(
        self,
        space_id: str,
        message_id: str | None = None,
        *,
        after: str | None = None,
        limit: int | None = None,
        all: bool = False,
    ) -> list[Message]:
        items = list(self.messages.get(space_id, []))
        return items[-limit:] if limit else items

    async def inbox(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for space_id, messages in self.messages.items():
            for message in messages:
                if self.node_id and self.node_id in message.refs.nodes:
                    rows.append(
                        {
                            "space_id": space_id,
                            "sender": message.sender,
                            "content": message.content,
                        }
                    )
        return rows

    async def close(self) -> None:
        return None

    def set_identity(self, node_id: str, token: str) -> None:
        self.node_id = node_id or None
        self.token = token or None


@pytest.fixture
def ioa_context(tmp_path, monkeypatch):
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    client = FakeIOAClient()
    _mock_ensure = AsyncMock(return_value=("node-task-1", "tok-task-1"))
    monkeypatch.setattr("intent_claw.ioa.task_identity.ensure_task_ioa_node", _mock_ensure)
    monkeypatch.setattr("intent_claw.ioa.runtime.ensure_task_ioa_node", _mock_ensure)
    client.nodes.append(Node(id="node-task-1", name="aide.task.aide.task-1", meta={"role": "task", "workspace": "aide", "task_id": "task-1"}))
    client.nodes.append(Node(id="node-handoff", name="aide.handoff.aide", meta={"role": "handoff", "workspace": "aide"}))
    monkeypatch.setattr(
        "resources.tools.handoff.handoff.ensure_workspace_handoff_ioa_node",
        AsyncMock(return_value=("node-handoff", "tok-handoff")),
    )
    monkeypatch.setattr(
        "resources.tools.handoff.handoff.resolve_ioa_base_url",
        lambda: "http://ioa.test",
    )
    monkeypatch.setattr(
        "resources.tools.handoff.handoff.resolve_ioa_access_key",
        lambda: "test-ak",
    )

    def _handoff_client_factory(*args, **kwargs):
        node_id = kwargs.get("node_id")
        if isinstance(node_id, str) and node_id:
            client.node_id = node_id
        return client

    monkeypatch.setattr("resources.tools.handoff.handoff.IOAClient", _handoff_client_factory)
    from intent_claw.ioa.task_identity import TaskIOANodeStore
    TaskIOANodeStore().save("aide", "task-1", "node-task-1", "aide.task.aide.task-1", ioa_token="tok-task-1")
    ctx_token = ToolContext(
        workspace_name="aide",
        request=RequestContext(
            channel="task",
            session_id="session-1",
            metadata={"workspace_name": "aide", "task_id": "task-1"},
        ),
    ).apply()
    ioa_token = _current_ioa_client.set(client)
    try:
        yield client
    finally:
        _current_ioa_client.reset(ioa_token)
        ToolContext.restore(ctx_token)
        reset_engines()


@pytest.mark.anyio
async def test_team_tools_use_workspace_space_and_task_node(
    ioa_context: FakeIOAClient,
) -> None:
    import resources.tools.team.team as team_tool

    assert (
        await team_tool.team_create("reviewers", "Review coordination")
        == "Team 'reviewers' ready."
    )
    assert (
        await team_tool.team_send("reviewers", "ready for review")
        == "Sent to team 'reviewers'."
    )

    messages = json.loads(await team_tool.team_read("reviewers"))
    assert messages[-1]["text"] == "ready for review"
    assert "workspace" not in messages[-1]
    assert "task_id" not in messages[-1]
    assert "type" not in messages[-1]
    assert messages[-1]["team"] == "reviewers"
    space = ioa_context.spaces["aide.workspace.aide"]
    wire_message = ioa_context.messages[space.id][-1]
    assert wire_message.content_type == "team"
    assert "type" not in wire_message.content
    assert "aide.workspace.aide" in ioa_context.spaces
    assert ioa_context.node_id == "node-task-1"

    members = json.loads(await team_tool.team_members("reviewers"))
    assert members == [{"task_id": "task-1"}]

    discovered = json.loads(await team_tool.team_discover(role="task"))
    assert discovered == [
        {
            "task_id": "task-1",
            "role": "task",
        }
    ]


def test_team_tool_uses_instance_bound_ioa_service_inside_mtp_bridge(tmp_path, monkeypatch) -> None:
    from intent_core.runtime.context import IntentContext
    from intent_core.runtime.instance_context import bind_instance_context
    from intent_claw.tools.context import (
        RuntimeToolServices,
        bind_instance_tool_services,
        restore_instance_tool_services,
    )
    from mtp.runtime import Instance

    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    client = FakeIOAClient()
    instance = Instance()
    metadata = {
        "workspace_name": "aide",
        "task_id": "task-1",
        "channel": "task",
        "session_id": "task-1:abc123",
    }
    bind_instance_context(
        instance,
        request_metadata=metadata,
        apg_context=IntentContext(),
        execution_id="exec-1",
        node_id="action",
        node_name="Action",
    )
    _mock_ensure = AsyncMock(return_value=("node-task-1", "tok-task-1"))
    monkeypatch.setattr("intent_claw.ioa.task_identity.ensure_task_ioa_node", _mock_ensure)
    monkeypatch.setattr("intent_claw.ioa.runtime.ensure_task_ioa_node", _mock_ensure)
    previous = bind_instance_tool_services(
        instance,
        RuntimeToolServices(ioa_client=client),
    )

    import resources.tools.team.team as team_tool

    instance.register_builtin(
        "team_create", instance._ensure_sync_builtin(team_tool.team_create)
    )

    try:
        output = instance.exec_sync(
            code="result = team_create('reviewers', 'Review coordination')"
        )
    finally:
        restore_instance_tool_services(instance, previous)
        reset_engines()

    assert output.stderr == ""
    assert output.result == "Team 'reviewers' ready."
    assert client.node_id == "node-task-1"
    assert client.token == "tok-task-1"
    assert "aide.workspace.aide" in client.spaces


@pytest.mark.anyio
async def test_team_mechanism_functions_require_mtp_tool_invocation(
    ioa_context: FakeIOAClient,
) -> None:
    from mtp.runtime import ToolCallBlockedError
    from intent_claw.tools.team import do_team_send

    with pytest.raises(ToolCallBlockedError, match="aide.team.team_send"):
        await do_team_send("reviewers", "must not bypass")


@pytest.mark.anyio
async def test_direct_ioa_context_import_cannot_bypass_mtp_tool(
    ioa_context: FakeIOAClient,
) -> None:
    from mtp.runtime import ToolCallBlockedError
    from intent_claw.ioa.runtime import optional_task_ioa_context

    with pytest.raises(ToolCallBlockedError, match="IOA client"):
        async with optional_task_ioa_context() as ctx:
            raise AssertionError(f"raw IOA context leaked: {ctx!r}")


def test_ioa_tool_url_uses_typed_tool_context_var() -> None:
    from intent_claw.ioa.runtime import resolve_ioa_base_url

    token = ToolContext(vars={"ioa_base_url": "http://ctx.example/ioa/"}).apply()
    try:
        assert resolve_ioa_base_url() == "http://ctx.example/ioa"
    finally:
        ToolContext.restore(token)


def test_workspace_tool_vars_include_configured_ioa_without_runtime() -> None:
    from intent_config import AideConfig
    from intent_claw.tool_manager import WorkspaceToolManager

    manager = object.__new__(WorkspaceToolManager)
    manager._workspace_manager = None
    manager._workspace_name = "aide"
    manager._config = AideConfig()
    manager._config.claw.ioa.base_url = "http://127.0.0.1:19100/"
    manager._config.claw.ioa.access_key = "ak"
    manager._config.claw.ioa.token = "tok"

    assert manager._ioa_tool_vars() == {
        "ioa_base_url": "http://127.0.0.1:19100",
        "ioa_access_key": "ak",
        "ioa_token": "tok",
    }


@pytest.mark.anyio
async def test_handoff_defaults_to_workspace_space(ioa_context: FakeIOAClient) -> None:
    import resources.tools.handoff.handoff as handoff_tool

    result = await handoff_tool.handoff(
        message="finish the review",
        title="Continue analysis",
        task_id="task-1",
    )

    assert result == "Handed off 'Continue analysis'."
    space = ioa_context.spaces["aide.workspace.aide"]
    message = ioa_context.messages[space.id][0]
    sender = next(
        node for node in ioa_context.nodes if node.name == "aide.task.aide.task-1"
    )
    receiver = next(
        node for node in ioa_context.nodes if node.name == "aide.handoff.aide"
    )
    assert message.content_type == "handoff"
    assert "type" not in message.content
    assert message.content["title"] == "Continue analysis"
    assert message.content["message"] == "finish the review"
    assert "source" not in message.content
    assert message.sender == sender.id
    assert message.refs.messages == []
    assert message.refs.nodes == [sender.id, receiver.id]
    assert {node.name for node in space.nodes} == {
        "aide.task.aide.task-1",
        "aide.handoff.aide",
    }
    assert space.id not in ioa_context.schemas


@pytest.mark.anyio
async def test_handoff_accepts_task_name_as_target_identity(
    ioa_context: FakeIOAClient,
) -> None:
    import resources.tools.handoff.handoff as handoff_tool

    from intent_claw.ioa.task_identity import TaskIOANodeStore
    from intent_claw.models.task import TaskRecord
    from intent_claw.task.store import TaskStore

    TaskStore().save(TaskRecord(
        id="con-task-id",
        workspace="aide",
        name="debate-con",
        task_dir="",
    ))
    TaskIOANodeStore().save(
        "aide",
        "con-task-id",
        "node-debate-con",
        "aide.task.aide.con-task-id",
        ioa_token="tok-con",
    )
    ioa_context.nodes.append(Node(
        id="node-debate-con",
        name="aide.task.aide.con-task-id",
        meta={"role": "task", "workspace": "aide", "task_id": "con-task-id"},
    ))

    result = await handoff_tool.handoff(
        message="respond from the negative side",
        title="Negative reply",
        task_id="debate-con",
    )

    assert result == "Handed off 'Negative reply'."
    space = ioa_context.spaces["aide.workspace.aide"]
    message = ioa_context.messages[space.id][0]
    receiver = next(
        node for node in ioa_context.nodes if node.name == "aide.handoff.aide"
    )
    assert message.refs.nodes == ["node-debate-con", receiver.id]


@pytest.mark.anyio
async def test_handoff_routes_to_workspace_receiver_without_exposing_node_id(
    ioa_context: FakeIOAClient,
) -> None:
    import resources.tools.handoff.handoff as handoff_tool

    result = await handoff_tool.handoff(
        message="handle targeted work",
        title="Take workspace work",
        task_id="task-1",
    )

    assert result == "Handed off 'Take workspace work'."
    space = ioa_context.spaces["aide.workspace.aide"]
    message = ioa_context.messages[space.id][0]
    receiver = next(
        node for node in ioa_context.nodes if node.name == "aide.handoff.aide"
    )
    sender = next(
        node for node in ioa_context.nodes if node.name == "aide.task.aide.task-1"
    )
    assert message.refs.nodes == [sender.id, receiver.id]
    assert receiver.id in {node.id for node in space.nodes}


@pytest.mark.anyio
async def test_handoff_reply_refs_current_ioa_message(ioa_context: FakeIOAClient) -> None:
    import resources.tools.handoff.handoff as handoff_tool

    token = ToolContext(
        workspace_name="aide",
        request=RequestContext(
            channel="handoff",
            session_id="handoff:source-task",
            task_id="task-1",
            metadata={"workspace_name": "aide", "task_id": "task-1"},
            ioa=IOARequestContext(reply_to_message_id="msg-root"),
        ),
    ).apply()
    try:
        result = await handoff_tool.handoff(
            message="continue in the same debate thread",
            title="Counter-argument handoff",
            task_id="task-1",
        )
    finally:
        ToolContext.restore(token)

    assert result == "Handed off 'Counter-argument handoff'."
    space = ioa_context.spaces["aide.workspace.aide"]
    message = ioa_context.messages[space.id][0]
    receiver = next(
        node for node in ioa_context.nodes if node.name == "aide.handoff.aide"
    )
    assert message.refs.messages == ["msg-root"]
    sender = next(
        node for node in ioa_context.nodes if node.name == "aide.task.aide.task-1"
    )
    assert message.refs.nodes == [sender.id, receiver.id]


@pytest.mark.anyio
async def test_handoff_multi_target_sends_independent_routed_messages(
    ioa_context: FakeIOAClient,
) -> None:
    import resources.tools.handoff.handoff as handoff_tool

    from intent_claw.ioa.task_identity import TaskIOANodeStore
    store = TaskIOANodeStore()
    store.save("aide", "affirmative", "node-aff", "aide.task.aide.affirmative", ioa_token="tok-aff")
    store.save("aide", "negative", "node-neg", "aide.task.aide.negative", ioa_token="tok-neg")
    ioa_context.nodes.append(Node(id="node-aff", name="aide.task.aide.affirmative", meta={}))
    ioa_context.nodes.append(Node(id="node-neg", name="aide.task.aide.negative", meta={}))

    token = ToolContext(
        workspace_name="aide",
        request=RequestContext(
            channel="task",
            session_id="session-1",
            task_id="task-1",
            metadata={"workspace_name": "aide", "task_id": "task-1"},
            ioa=IOARequestContext(reply_to_message_id="msg-root"),
        ),
    ).apply()
    try:
        result = await handoff_tool.handoff(
            targets=[
                {
                    "title": "Prepare affirmative opening",
                    "message": "Argue for the downtown car ban",
                    "task_id": "affirmative",
                },
                {
                    "title": "Prepare negative opening",
                    "message": "Argue against the downtown car ban",
                    "task_id": "negative",
                },
            ],
        )
    finally:
        ToolContext.restore(token)

    assert result.startswith("Handed off 2 targets in parallel")
    space = ioa_context.spaces["aide.workspace.aide"]
    messages = ioa_context.messages[space.id]
    assert [message.content["title"] for message in messages] == [
        "Prepare affirmative opening",
        "Prepare negative opening",
    ]
    affirmative_msg, negative_msg = messages

    sender = next(
        node for node in ioa_context.nodes if node.name == "aide.task.aide.task-1"
    )
    receiver = next(
        node for node in ioa_context.nodes if node.name == "aide.handoff.aide"
    )
    affirmative = next(
        node for node in ioa_context.nodes if node.name == "aide.task.aide.affirmative"
    )
    negative = next(
        node for node in ioa_context.nodes if node.name == "aide.task.aide.negative"
    )

    assert {message.sender for message in [affirmative_msg, negative_msg]} == {sender.id}
    assert [message.refs.messages for message in [affirmative_msg, negative_msg]] == [
        ["msg-root"],
        ["msg-root"],
    ]
    assert [set(message.refs.nodes) for message in [affirmative_msg, negative_msg]] == [
        {affirmative.id, receiver.id},
        {negative.id, receiver.id},
    ]
    assert all("task_id" not in message.content for message in [affirmative_msg, negative_msg])
    assert all("target_task" not in message.content for message in [affirmative_msg, negative_msg])
