"""Tests for HandoffChannel — message formatting and polling logic."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from pydantic import ValidationError

from intent_claw.channels.handoff import HandoffChannel
from intent_claw.ioa.models import Message, Ref, SpaceInfo
from intent_claw.models.handoff import Handoff


def _handoff(raw: dict[str, Any]) -> Handoff:
    return Handoff.model_validate(raw["content"])


class TestFormatHandoff:
    """Unit tests for HandoffChannel._format_handoff()."""

    def test_full_handoff_message(self) -> None:
        raw = {
            "id": "msg-1",
            "sender": "node-sender",
            "content": {
                "title": "Security Review",
                "message": "Review code for vulnerabilities. Static analysis complete. Found SQL injection and XSS. Dynamic testing pending. No schema changes allowed.",
            },
        }
        text = HandoffChannel._format_handoff(_handoff(raw))
        assert text.startswith("<handoff>")
        assert text.endswith("</handoff>")
        assert "Security Review" in text
        assert "Review code for vulnerabilities" in text

    def test_minimal_handoff(self) -> None:
        raw = {"content": {}}
        text = HandoffChannel._format_handoff(_handoff(raw))
        assert text.startswith("<handoff>")
        assert "(untitled)" in text
        assert text.endswith("</handoff>")

    def test_title_only(self) -> None:
        raw = {"content": {"title": "Quick task"}}
        text = HandoffChannel._format_handoff(_handoff(raw))
        assert "<handoff>\nQuick task\n</handoff>" == text

    def test_extra_fields_do_not_affect_formatting(self) -> None:
        raw = {
            "content": {
                "title": "Test",
                "custom_field": "custom_value",
                "priority": "high",
            },
        }
        assert HandoffChannel._format_handoff(_handoff(raw)) == "<handoff>\nTest\n</handoff>"

    def test_non_dict_content(self) -> None:
        raw = {"content": "just a string"}
        with pytest.raises(ValidationError):
            HandoffChannel._format_handoff(_handoff(raw))

    def test_empty_message(self) -> None:
        raw = {"content": {"title": "T", "message": ""}}
        text = HandoffChannel._format_handoff(_handoff(raw))
        assert "<handoff>\nT\n</handoff>" == text

    def test_source_extra_field_does_not_affect_formatting(self) -> None:
        raw = {"content": {"title": "T", "source": {"workspace": "w1"}}}
        assert HandoffChannel._format_handoff(_handoff(raw)) == "<handoff>\nT\n</handoff>"


class TestPollInbox:
    """Tests for HandoffChannel._poll_inbox() using mock IOA client."""

    @pytest.fixture
    def channel(self) -> HandoffChannel:
        from intent_claw.channels.config import HandoffConfig
        config = HandoffConfig(name="handoff", poll_interval=1.0)
        ch = HandoffChannel(config)
        ch._owner_workspace = "test-ws"
        return ch

    @pytest.mark.anyio
    async def test_poll_calls_deliver_handoff(self, monkeypatch, channel: HandoffChannel) -> None:
        def _resolve(node_id: str):
            if node_id == "node-abc":
                return SimpleNamespace(task_id="task-abc")
            if node_id == "task-node-target":
                return SimpleNamespace(task_id="target-task")
            return None

        monkeypatch.setattr("intent_claw.channels.handoff.resolve_task_from_ioa_node", _resolve)
        mock_client = AsyncMock()
        mock_client.node_id = "receiver-node"
        mock_client.read = AsyncMock(return_value=[
            Message(
                id="msg-1",
                sender="node-abc",
                content_type="handoff",
                content={"title": "Task A", "message": "do stuff"},
                refs=Ref(nodes=["task-node-target", "receiver-node"]),
            ),
        ])
        channel._ioa_client = mock_client
        channel._workspace_space_id = "sp-1"
        channel._cursor_space_id = "sp-1"
        channel._deliver_handoff = AsyncMock()

        await channel._poll_inbox()

        channel._deliver_handoff.assert_called_once()
        call_kwargs = channel._deliver_handoff.call_args
        assert call_kwargs.kwargs["sender_task_id"] == "task-abc"
        assert "Task A" in call_kwargs.kwargs["content"]
        assert call_kwargs.kwargs["content"].startswith("<handoff>")
        assert call_kwargs.kwargs["target_task_id"] == "target-task"
        assert call_kwargs.kwargs["reply_to_message_id"] == "msg-1"
        assert channel._last_seen_id == "msg-1"

    @pytest.mark.anyio
    async def test_poll_routes_via_refs_nodes(self, monkeypatch, channel: HandoffChannel) -> None:
        """Target task is resolved from refs.nodes, not content fields."""
        def _resolve(sender):
            if sender == "node-abc":
                return SimpleNamespace(task_id="sender-task")
            if sender == "task-node-exploit":
                return SimpleNamespace(task_id="exploit-task")
            return None

        monkeypatch.setattr(
            "intent_claw.channels.handoff.resolve_task_from_ioa_node",
            _resolve,
        )
        mock_client = AsyncMock()
        mock_client.node_id = "receiver-node"
        mock_client.read = AsyncMock(return_value=[
            Message(
                id="msg-1",
                sender="node-abc",
                content_type="handoff",
                content={"title": "Targeted", "message": "test"},
                refs=Ref(nodes=["task-node-exploit", "receiver-node"]),
            ),
        ])
        channel._ioa_client = mock_client
        channel._workspace_space_id = "sp-1"
        channel._cursor_space_id = "sp-1"
        channel._deliver_handoff = AsyncMock()

        await channel._poll_inbox()

        channel._deliver_handoff.assert_called_once()
        call_kwargs = channel._deliver_handoff.call_args
        assert call_kwargs.kwargs["target_task_id"] == "exploit-task"

    @pytest.mark.anyio
    async def test_poll_rejects_receiver_only_handoff(self, monkeypatch, channel: HandoffChannel) -> None:
        monkeypatch.setattr(
            "intent_claw.channels.handoff.resolve_task_from_ioa_node",
            lambda sender: SimpleNamespace(task_id="task-abc"),
        )
        mock_client = AsyncMock()
        mock_client.node_id = "receiver-node"
        mock_client.read = AsyncMock(return_value=[
            Message(
                id="msg-1",
                sender="node-abc",
                content_type="handoff",
                content={"title": "Broadcast"},
                refs=Ref(nodes=["receiver-node"]),
            ),
        ])
        channel._ioa_client = mock_client
        channel._workspace_space_id = "sp-1"
        channel._cursor_space_id = "sp-1"
        channel._deliver_handoff = AsyncMock()

        with pytest.raises(RuntimeError, match="no target task node"):
            await channel._poll_inbox()

        channel._deliver_handoff.assert_not_called()

    @pytest.mark.anyio
    async def test_poll_passes_after_cursor(self, channel: HandoffChannel) -> None:
        mock_client = AsyncMock()
        mock_client.read = AsyncMock(return_value=[])
        channel._ioa_client = mock_client
        channel._workspace_space_id = "sp-1"
        channel._last_seen_id = "msg-prev"

        await channel._poll_inbox()

        mock_client.read.assert_called_once_with("sp-1", after="msg-prev")

    @pytest.mark.anyio
    async def test_poll_empty_inbox(self, channel: HandoffChannel) -> None:
        mock_client = AsyncMock()
        mock_client.read = AsyncMock(return_value=[])
        channel._ioa_client = mock_client
        channel._workspace_space_id = "sp-1"
        channel._cursor_space_id = "sp-1"
        channel._deliver_handoff = AsyncMock()

        await channel._poll_inbox()

        channel._deliver_handoff.assert_not_called()
        assert channel._last_seen_id is None

    @pytest.mark.anyio
    async def test_poll_ignores_non_handoff_messages(self, channel: HandoffChannel) -> None:
        mock_client = AsyncMock()
        mock_client.read = AsyncMock(return_value=[
            Message(id="msg-1", sender="n1", content_type="team", content={"team": "ops", "text": "hello"}),
        ])
        channel._ioa_client = mock_client
        channel._workspace_space_id = "sp-1"
        channel._cursor_space_id = "sp-1"
        channel._deliver_handoff = AsyncMock()

        await channel._poll_inbox()

        channel._deliver_handoff.assert_not_called()
        assert channel._last_seen_id == "msg-1"

    @pytest.mark.anyio
    async def test_poll_rejoins_when_cursor_or_space_is_stale(
        self,
        channel: HandoffChannel,
    ) -> None:
        request = httpx.Request("GET", "http://ioa/spaces/old/messages")
        response = httpx.Response(404, request=request)
        mock_client = AsyncMock()
        mock_client.read = AsyncMock(
            side_effect=[
                httpx.HTTPStatusError(
                    "not found",
                    request=request,
                    response=response,
                ),
                [],
            ]
        )
        mock_client.space = AsyncMock(
            return_value=SpaceInfo(
                id="sp-new",
                name="aide.workspace.test-ws",
                nodes=[],
                message_count=0,
            )
        )
        channel._ioa_client = mock_client
        channel._workspace_space_id = "sp-old"
        channel._last_seen_id = "msg-old"
        channel._deliver_handoff = AsyncMock()

        await channel._poll_inbox()

        mock_client.space.assert_called_once_with(
            "aide.workspace.test-ws",
            "Workspace message space for test-ws",
            tags=["aide", "workspace:test-ws", "workspace"],
        )
        channel._deliver_handoff.assert_not_called()
        assert channel._workspace_space_id == "sp-new"
        assert channel._last_seen_id is None
        assert channel._cursor_space_id == "sp-new"

    @pytest.mark.anyio
    async def test_poll_multiple_messages(self, monkeypatch, channel: HandoffChannel) -> None:
        def _resolve(node_id: str):
            if node_id.startswith("target-"):
                return SimpleNamespace(task_id=f"task-{node_id.removeprefix('target-')}")
            return SimpleNamespace(task_id=f"task-{node_id}")

        monkeypatch.setattr("intent_claw.channels.handoff.resolve_task_from_ioa_node", _resolve)
        mock_client = AsyncMock()
        mock_client.node_id = "receiver-node"
        mock_client.read = AsyncMock(return_value=[
            Message(
                id="msg-1",
                sender="n1",
                content_type="handoff",
                content={"title": "A"},
                refs=Ref(nodes=["target-a", "receiver-node"]),
            ),
            Message(
                id="msg-2",
                sender="n2",
                content_type="handoff",
                content={"title": "B"},
                refs=Ref(nodes=["target-b", "receiver-node"]),
            ),
        ])
        channel._ioa_client = mock_client
        channel._workspace_space_id = "sp-1"
        channel._cursor_space_id = "sp-1"
        channel._deliver_handoff = AsyncMock()

        await channel._poll_inbox()

        assert channel._deliver_handoff.call_count == 2
        assert channel._last_seen_id == "msg-2"

    @pytest.mark.anyio
    async def test_no_client_is_noop(self, channel: HandoffChannel) -> None:
        channel._ioa_client = None
        channel._deliver_handoff = AsyncMock()

        await channel._poll_inbox()

        channel._deliver_handoff.assert_not_called()

    @pytest.mark.anyio
    async def test_no_space_joins_before_polling(self, channel: HandoffChannel) -> None:
        mock_client = AsyncMock()
        mock_client.read = AsyncMock(return_value=[])
        mock_client.space = AsyncMock(
            return_value=SpaceInfo(
                id="sp-1",
                name="aide.workspace.test-ws",
                nodes=[],
                message_count=0,
            )
        )
        channel._ioa_client = mock_client
        channel._workspace_space_id = None
        channel._deliver_handoff = AsyncMock()

        await channel._poll_inbox()

        mock_client.space.assert_called_once_with(
            "aide.workspace.test-ws",
            "Workspace message space for test-ws",
            tags=["aide", "workspace:test-ws", "workspace"],
        )
        assert mock_client.read.call_args_list[0].kwargs == {"all": True}
        assert mock_client.read.call_args_list[1].kwargs == {"after": None}
        channel._deliver_handoff.assert_not_called()

    @pytest.mark.anyio
    async def test_join_bootstraps_new_space_to_tail(self, channel: HandoffChannel) -> None:
        mock_client = AsyncMock()
        mock_client.space = AsyncMock(
            return_value=SpaceInfo(
                id="sp-1",
                name="aide.workspace.test-ws",
                nodes=[],
                message_count=2,
            )
        )
        mock_client.read = AsyncMock(return_value=[
            Message(id="msg-1", sender="n1", content_type="handoff", content={}),
            Message(id="msg-2", sender="n2", content_type="handoff", content={}),
        ])
        channel._ioa_client = mock_client
        channel._persist_cursor = Mock()  # type: ignore[method-assign]

        await channel._join_workspace_space()

        mock_client.read.assert_called_once_with("sp-1", all=True)
        assert channel._last_seen_id == "msg-2"
        assert channel._cursor_space_id == "sp-1"

    @pytest.mark.anyio
    async def test_join_keeps_existing_cursor_for_same_space(self, channel: HandoffChannel) -> None:
        mock_client = AsyncMock()
        mock_client.space = AsyncMock(
            return_value=SpaceInfo(
                id="sp-1",
                name="aide.workspace.test-ws",
                nodes=[],
                message_count=2,
            )
        )
        channel._ioa_client = mock_client
        channel._last_seen_id = "msg-prev"
        channel._cursor_space_id = "sp-1"

        await channel._join_workspace_space()

        mock_client.read.assert_not_called()
        assert channel._last_seen_id == "msg-prev"
