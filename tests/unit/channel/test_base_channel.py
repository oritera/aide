from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from intent_claw.channels.base import BaseChannel
from intent_claw.models.ingress import SourceConfig


class _DummyChannel(BaseChannel):
    def __init__(self) -> None:
        super().__init__(SourceConfig(name="dummy"))

    async def stop(self) -> None:
        return None

    async def send(self, msg) -> None:
        return None


@pytest.mark.asyncio
async def test_handle_message_routes_to_owner_workspace() -> None:
    channel = _DummyChannel()
    gateway = AsyncMock()
    await channel.start(gateway)
    channel.set_owner_workspace("alpha")

    await channel._handle_message(
        sender_id="user-1",
        session_id="session-1",
        content="hello",
    )

    gateway.submit_input.assert_awaited_once()
    request = gateway.submit_input.await_args.args[0]
    assert request.channel == "dummy"
    assert request.session_id == "session-1"
    assert request.content == "hello"
    assert request.metadata["sender_id"] == "user-1"
    assert gateway.submit_input.await_args.kwargs == {"workspace": "alpha", "wait": False}
