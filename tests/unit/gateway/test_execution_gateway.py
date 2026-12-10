"""Tests for ExecutionGateway — bindings, explicit routing, and delivery."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.models.ingress import ChannelBinding
from fixtures import make_mock_executor, make_mock_workspace_manager, make_request


def _make_gateway(
    *,
    default_workspace: str = "",
    workspaces: dict | None = None,
) -> tuple[ExecutionGateway, MagicMock]:
    wm = make_mock_workspace_manager(workspaces=workspaces)
    return ExecutionGateway(wm, default_workspace=default_workspace), wm


class TestExecutionGatewayResolve:
    def test_binding_lookup_exact_match(self) -> None:
        gateway, _ = _make_gateway(default_workspace="fallback")
        gateway.register_bindings("ws-bound", [
            ChannelBinding(channel="telegram", session_id="user-42"),
        ])

        assert gateway.resolve(make_request(channel="telegram", session_id="user-42")) == "ws-bound"

    def test_binding_lookup_miss_raises(self) -> None:
        gateway, _ = _make_gateway(default_workspace="fallback")
        gateway.register_bindings("ws-bound", [
            ChannelBinding(channel="telegram", session_id="user-42"),
        ])

        with pytest.raises(ValueError, match="Cannot resolve workspace"):
            gateway.resolve(make_request(channel="telegram", session_id="other"))

    def test_binding_without_session_id_is_ignored(self) -> None:
        gateway, _ = _make_gateway(default_workspace="fallback")
        gateway.register_bindings("ws-bound", [
            ChannelBinding(channel="telegram", session_id=""),
        ])

        with pytest.raises(ValueError, match="Cannot resolve workspace"):
            gateway.resolve(make_request(channel="telegram", session_id="any"))

    def test_db_lookup_caches_binding(self, monkeypatch: pytest.MonkeyPatch) -> None:
        gateway, _ = _make_gateway(default_workspace="")

        class FakeStore:
            def get_workspace(self, channel: str, session_id: str) -> str | None:
                if channel == "api" and session_id == "sess-7":
                    return "ws-db"
                return None

        monkeypatch.setattr("intent_claw.workspace.binding_store.BindingStore", FakeStore)

        request = make_request(channel="api", session_id="sess-7")
        assert gateway.resolve(request) == "ws-db"
        assert gateway._bindings[("api", "sess-7")] == "ws-db"

    def test_no_match_no_default_raises(self) -> None:
        gateway, _ = _make_gateway(default_workspace="")

        with pytest.raises(ValueError, match="Cannot resolve workspace"):
            gateway.resolve(make_request(channel="unknown", session_id="missing"))

    def test_unregister_only_removes_target_workspace(self) -> None:
        gateway, _ = _make_gateway(default_workspace="fallback")
        gateway.register_bindings("ws-a", [ChannelBinding(channel="ch", session_id="s1")])
        gateway.register_bindings("ws-b", [ChannelBinding(channel="ch", session_id="s2")])

        gateway.unregister_bindings("ws-a")

        assert gateway.resolve(make_request(channel="ch", session_id="s2")) == "ws-b"
        with pytest.raises(ValueError, match="Cannot resolve workspace"):
            gateway.resolve(make_request(channel="ch", session_id="s1"))


class TestExecutionGatewayDeliver:
    @pytest.mark.asyncio
    async def test_deliver_resolves_workspace_and_submits(self) -> None:
        executor = make_mock_executor(submit_return="response-text")
        gateway, wm = _make_gateway(default_workspace="ws-1", workspaces={"ws-1": executor})
        gateway.register_bindings("ws-1", [ChannelBinding(channel="cli", session_id="sess-1")])

        request = make_request(channel="cli", session_id="sess-1", content="hello")
        result = await gateway.deliver(request)

        assert result == "response-text"
        wm.ensure_started.assert_awaited_once_with("ws-1")
        wm.bind_workspace.assert_called_once_with("ws-1", request.channel, request.session_id)
        executor.submit.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_deliver_with_explicit_workspace_skips_resolve(self) -> None:
        executor = make_mock_executor()
        gateway, wm = _make_gateway(default_workspace="other", workspaces={"explicit-ws": executor})
        gateway.resolve = MagicMock(return_value="unexpected")

        await gateway.deliver(make_request(), workspace="explicit-ws")

        gateway.resolve.assert_not_called()
        wm.ensure_started.assert_awaited_once_with("explicit-ws")

    @pytest.mark.asyncio
    async def test_deliver_passes_timeout_params(self) -> None:
        executor = make_mock_executor()
        gateway, _ = _make_gateway(default_workspace="ws", workspaces={"ws": executor})

        await gateway.deliver(make_request(), workspace="ws", queue_timeout=5.0, execution_timeout=30.0)

        _, kwargs = executor.submit.call_args
        assert kwargs["queue_timeout"] == 5.0
        assert kwargs["execution_timeout"] == 30.0

    @pytest.mark.asyncio
    async def test_deliver_preserves_task_id(self) -> None:
        executor = make_mock_executor()
        gateway, _ = _make_gateway(default_workspace="ws", workspaces={"ws": executor})

        await gateway.deliver(make_request(task_id="task-123"), workspace="ws")

        submitted = executor.submit.call_args.args[0]
        assert submitted.task_id == "task-123"

    @pytest.mark.asyncio
    async def test_deliver_wait_false_returns_none(self) -> None:
        executor = make_mock_executor(submit_return=None)
        gateway, _ = _make_gateway(default_workspace="ws", workspaces={"ws": executor})

        result = await gateway.deliver(make_request(), workspace="ws", wait=False)

        assert result is None
        _, kwargs = executor.submit.call_args
        assert kwargs["wait"] is False


class TestExecutionGatewaySubmitInput:
    @pytest.mark.asyncio
    async def test_submit_input_uses_executor_submit_input(self) -> None:
        executor = make_mock_executor(submit_return=None)
        gateway, wm = _make_gateway(default_workspace="ws-1", workspaces={"ws-1": executor})
        gateway.register_bindings("ws-1", [ChannelBinding(channel="cli", session_id="sess-1")])

        result = await gateway.submit_input(
            make_request(channel="cli", session_id="sess-1", content="hello"),
            wait=False,
        )

        assert result is None
        wm.ensure_started.assert_awaited_once_with("ws-1")
        executor.submit_input.assert_awaited_once()
        executor.submit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_submit_input_binds_workspace_before_enqueue(self) -> None:
        executor = make_mock_executor(submit_return=None)
        gateway, wm = _make_gateway(default_workspace="ws-1", workspaces={"ws-1": executor})
        request = make_request(channel="cli", session_id="chat-42")

        await gateway.submit_input(request, workspace="ws-1", wait=False)

        wm.bind_workspace.assert_called_once_with("ws-1", "cli", "chat-42")
