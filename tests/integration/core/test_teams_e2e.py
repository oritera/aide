"""End-to-end tests for the IOA-native team application protocol.

Team is a semantic label inside the workspace IOA message space. Team
membership is derived from the task-to-node mechanism index. Team message
content stays semantic and closed.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from intent_claw.ioa.client import IOAClient
from intent_claw.ioa.models import Ref
from intent_claw.ioa.runtime import workspace_ioa_space_name
from intent_claw.ioa.task_identity import TaskIOANodeStore, task_ioa_node_name
from intent_claw.models.runtime import RequestContext
from intent_claw.store import init_global_db, reset_engines, set_global_root
from intent_claw.tools.context import ToolContext, _current_ioa_client


@dataclass
class MockTeamIOAServer:
    """Minimal IOA HTTP server for real IOAClient team E2E tests."""

    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    spaces: dict[str, dict[str, Any]] = field(default_factory=dict)
    space_names: dict[str, str] = field(default_factory=dict)
    space_nodes: dict[str, dict[str, str]] = field(default_factory=dict)
    messages: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    schemas: dict[str, dict[str, Any]] = field(default_factory=dict)

    def _gen_id(self) -> str:
        return uuid.uuid4().hex[:12]

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method

        if path == "/nodes" and method == "GET":
            return httpx.Response(200, json=list(self.nodes.values()))

        if path == "/nodes" and method == "POST":
            body = json.loads(request.content)
            for node in self.nodes.values():
                if node["name"] == body["name"]:
                    return httpx.Response(200, json=node)
            node_id = self._gen_id()
            node = {"id": node_id, "name": body["name"], "meta": body.get("meta", {})}
            self.nodes[node_id] = node
            return httpx.Response(200, json=node)

        if path == "/spaces" and method == "POST":
            body = json.loads(request.content)
            node_id = request.headers.get("x-node-id", "")
            name = body["name"]
            description = body.get("description", "")

            if name in self.space_names:
                space_id = self.space_names[name]
            else:
                space_id = self._gen_id()
                self.space_names[name] = space_id
                self.spaces[space_id] = {
                    "id": space_id,
                    "name": name,
                    "nodes": [],
                    "message_count": 0,
                }
                self.space_nodes[space_id] = {}
                self.messages[space_id] = []

            if node_id:
                self.space_nodes[space_id][node_id] = description
            return httpx.Response(200, json=self._space_payload(space_id))

        if path.startswith("/spaces/") and path.endswith("/messages"):
            space_id = path.split("/")[2]
            if method == "POST":
                body = json.loads(request.content)
                sender = request.headers.get("x-node-id", "")
                msg = {
                    "id": self._gen_id(),
                    "sender": sender,
                    "content_type": body.get("content_type", ""),
                    "content": body["content"],
                    "refs": body.get("refs", {"messages": [], "nodes": []}),
                }
                if "meta" in body and body["meta"]:
                    msg["meta"] = body["meta"]
                self.messages.setdefault(space_id, []).append(msg)
                self.spaces[space_id]["message_count"] = len(self.messages[space_id])
                return httpx.Response(200, json=msg)

            if method == "GET":
                params = dict(request.url.params)
                items = list(self.messages.get(space_id, []))
                after = params.get("after")
                if after:
                    seen = False
                    filtered: list[dict[str, Any]] = []
                    for item in items:
                        if seen:
                            filtered.append(item)
                        elif item["id"] == after:
                            seen = True
                    items = filtered
                limit = params.get("limit")
                if limit:
                    items = items[-int(limit):]
                return httpx.Response(200, json=items)

        return httpx.Response(404, json={"error": f"not found: {method} {path}"})

    def _space_payload(self, space_id: str) -> dict[str, Any]:
        space = dict(self.spaces[space_id])
        space["nodes"] = [
            {
                "id": node_id,
                "name": self.nodes[node_id]["name"],
                "description": description,
            }
            for node_id, description in self.space_nodes.get(space_id, {}).items()
            if node_id in self.nodes
        ]
        space["message_count"] = len(self.messages.get(space_id, []))
        return space

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle_request)


@pytest.fixture(autouse=True)
def ioa_identity_db(tmp_path):
    reset_engines()
    set_global_root(tmp_path)
    init_global_db()
    try:
        yield
    finally:
        reset_engines()


@pytest.fixture
def mock_server() -> MockTeamIOAServer:
    return MockTeamIOAServer()


def _make_client(server: MockTeamIOAServer) -> IOAClient:
    return IOAClient("http://ioa-team-test", transport=server.transport())


class TeamToolContext:
    def __init__(
        self,
        client: IOAClient,
        *,
        server: MockTeamIOAServer,
        workspace: str,
        task_id: str,
    ) -> None:
        self._client = client
        self._server = server
        self._workspace = workspace
        self._task_id = task_id
        self._ctx = ToolContext(
            workspace_name=workspace,
            vars={
                "ioa_base_url": client.base_url,
                "ioa_access_key": "test-ak",
            },
            request=RequestContext(
                channel="task",
                session_id=f"session-{task_id}",
                metadata={"workspace_name": workspace, "task_id": task_id},
            ),
        )
        self._ctx_token = None
        self._ioa_token = None
        self._previous_ensure_task = None

    def __enter__(self) -> TeamToolContext:
        from intent_claw.ioa import runtime as ioa_runtime

        async def _ensure_task_ioa_node(
            base_url: str,
            access_key: str,
            workspace: str,
            task_id: str,
        ) -> tuple[str, str]:
            node_name = task_ioa_node_name(workspace, task_id)
            node_id = f"node-{workspace}-{task_id}"
            token = f"tok-{workspace}-{task_id}"
            self._server.nodes[node_id] = {
                "id": node_id,
                "name": node_name,
                "meta": {"role": "task", "workspace": workspace, "task_id": task_id},
            }
            TaskIOANodeStore().save(
                workspace,
                task_id,
                node_id,
                node_name,
                ioa_token=token,
            )
            return node_id, token

        self._previous_ensure_task = ioa_runtime.ensure_task_ioa_node
        ioa_runtime.ensure_task_ioa_node = _ensure_task_ioa_node
        self._ctx_token = self._ctx.apply()
        self._ioa_token = _current_ioa_client.set(self._client)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._previous_ensure_task is not None:
            from intent_claw.ioa import runtime as ioa_runtime

            ioa_runtime.ensure_task_ioa_node = self._previous_ensure_task
        if self._ioa_token is not None:
            _current_ioa_client.reset(self._ioa_token)
        if self._ctx_token is not None:
            ToolContext.restore(self._ctx_token)


@pytest.mark.anyio
async def test_team_round_trips_over_real_ioa_http(mock_server: MockTeamIOAServer) -> None:
    import resources.tools.team.team as team_tool

    client = _make_client(mock_server)
    try:
        with TeamToolContext(client, server=mock_server, workspace="alpha", task_id="review-task"):
            assert await team_tool.team_create("reviewers", "Review coordination") == "Team 'reviewers' ready."
            assert await team_tool.team_send("reviewers", "ready for review") == "Sent to team 'reviewers'."
            messages = json.loads(await team_tool.team_read("reviewers"))
            members = json.loads(await team_tool.team_members("reviewers"))
            discovered = json.loads(await team_tool.team_discover(role="task"))

        assert messages == [{"team": "reviewers", "text": "ready for review"}]
        assert members == [{"task_id": "review-task"}]
        assert discovered == [{"task_id": "review-task", "role": "task"}]

        space_name = workspace_ioa_space_name("alpha")
        space_id = mock_server.space_names[space_name]
        wire_message = mock_server.messages[space_id][0]
        assert wire_message["content_type"] == "team"
        assert wire_message["content"] == {
            "team": "reviewers",
            "text": "ready for review",
        }
        assert "type" not in wire_message["content"]
        assert "node_id" not in wire_message["content"]
        assert "workspace" not in wire_message["content"]
        assert "task_id" not in wire_message["content"]

        indexed = TaskIOANodeStore().get("alpha", "review-task")
        assert indexed is not None
        assert indexed.ioa_node_id == wire_message["sender"]
    finally:
        await client.close()


@pytest.mark.anyio
async def test_multiple_tasks_join_same_team_without_exposing_node_ids(
    mock_server: MockTeamIOAServer,
) -> None:
    import resources.tools.team.team as team_tool

    task_a = _make_client(mock_server)
    task_b = _make_client(mock_server)
    try:
        with TeamToolContext(task_a, server=mock_server, workspace="alpha", task_id="planner"):
            assert await team_tool.team_create("ops", "Ops coordination") == "Team 'ops' ready."
            assert await team_tool.team_send("ops", "plan ready") == "Sent to team 'ops'."

        with TeamToolContext(task_b, server=mock_server, workspace="alpha", task_id="builder"):
            assert await team_tool.team_create("ops", "Ops coordination") == "Team 'ops' ready."
            assert await team_tool.team_send("ops", "build started") == "Sent to team 'ops'."
            messages = json.loads(await team_tool.team_read("ops"))
            members = json.loads(await team_tool.team_members("ops"))

        assert messages == [
            {"team": "ops", "text": "plan ready"},
            {"team": "ops", "text": "build started"},
        ]
        assert members == [{"task_id": "planner"}, {"task_id": "builder"}]
        assert all(set(item) == {"task_id"} for item in members)
    finally:
        await task_a.close()
        await task_b.close()


@pytest.mark.anyio
async def test_team_rejects_invalid_wire_payload(
    mock_server: MockTeamIOAServer,
) -> None:
    import resources.tools.team.team as team_tool

    client = _make_client(mock_server)
    try:
        with TeamToolContext(client, server=mock_server, workspace="alpha", task_id="reader"):
            await team_tool.team_create("closed", "Closed protocol")
            space = await client.space(workspace_ioa_space_name("alpha"), "writer")
            await client.send(
                space.id,
                {
                    "team": "closed",
                    "node_id": "leaked-node",
                },
                refs=Ref(),
                content_type="team",
            )

            with pytest.raises(ValidationError):
                await team_tool.team_read("closed")
    finally:
        await client.close()
