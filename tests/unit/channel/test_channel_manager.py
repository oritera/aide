from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest

from intent_claw.ingress.channel_manager import ChannelManager


def test_is_running_falls_back_to_channel_runtime_flag() -> None:
    manager = ChannelManager(MagicMock(), MagicMock())
    channel = MagicMock()
    channel._running = True
    manager.add("api", channel)

    assert manager.is_running("api") is True


class _BlockingChannel:
    def __init__(self) -> None:
        self._running = True
        self.cancelled = False
        self.started = asyncio.Event()

    async def start(self, gateway) -> None:
        self.started.set()
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def stop(self) -> None:
        self._running = False


@pytest.mark.asyncio
async def test_stop_all_waits_for_channel_tasks_to_finish() -> None:
    event_bus = MagicMock()
    manager = ChannelManager(event_bus, MagicMock())
    channel = _BlockingChannel()
    manager.add("dingtalk", channel)

    start_task = asyncio.create_task(manager.start_all())
    await channel.started.wait()

    await manager.stop_all()
    await start_task

    assert channel.cancelled is True
    assert manager._tasks == {}
