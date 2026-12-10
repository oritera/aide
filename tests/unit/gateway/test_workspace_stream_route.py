from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from intent_claw.gateway.routes.workspace import stream_session
from intent_core.runtime.event import EventBus


@pytest.mark.asyncio
async def test_stream_session_allows_gateway_only_workspace_instance() -> None:
    workspace_manager = MagicMock()
    workspace_manager.get_workspace.return_value = object()
    workspace_manager.get_instance.return_value = SimpleNamespace(agent_loop=None)

    response = await stream_session(
        "demo",
        "session-1",
        mgr=workspace_manager,
        event_bus=EventBus(),
    )

    assert response.media_type == "text/event-stream"
    workspace_manager.get_instance.assert_called_once_with("demo")
