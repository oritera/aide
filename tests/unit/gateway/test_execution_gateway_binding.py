from __future__ import annotations

import pytest

from fixtures import make_mock_executor, make_mock_workspace_manager, make_request
from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.models.ingress import ChannelBinding


@pytest.mark.asyncio
async def test_deliver_binds_resolved_session_to_workspace() -> None:
    executor = make_mock_executor(submit_return="ok")
    workspace_manager = make_mock_workspace_manager(workspaces={"ws-default": executor})
    gateway = ExecutionGateway(workspace_manager, default_workspace="ws-default")
    request = make_request(channel="api", session_id="binding-check")
    gateway.register_bindings("ws-default", [ChannelBinding(channel="api", session_id="binding-check")])

    result = await gateway.deliver(request)

    assert result == "ok"
    workspace_manager.ensure_started.assert_awaited_once_with("ws-default")
    workspace_manager.bind_workspace.assert_called_once_with("ws-default", "api", "binding-check")
    executor.submit.assert_awaited_once()


@pytest.mark.asyncio
async def test_deliver_binds_explicit_workspace_before_submit() -> None:
    executor = make_mock_executor(submit_return="ok")
    workspace_manager = make_mock_workspace_manager(workspaces={"ws-explicit": executor})
    gateway = ExecutionGateway(workspace_manager, default_workspace="fallback")
    request = make_request(channel="api", session_id="resume-check")

    await gateway.deliver(request, workspace="ws-explicit", wait=False)

    workspace_manager.ensure_started.assert_awaited_once_with("ws-explicit")
    workspace_manager.bind_workspace.assert_called_once_with("ws-explicit", "api", "resume-check")
    _, kwargs = executor.submit.call_args
    assert kwargs["wait"] is False
