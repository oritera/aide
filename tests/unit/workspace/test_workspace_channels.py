from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from intent_claw.workspace.channels import WorkspaceChannelService


@pytest.mark.asyncio
async def test_start_all_for_workspace_skips_channels_that_are_already_running() -> None:
    service = WorkspaceChannelService(
        workspace_store=MagicMock(),
        channel_manager=MagicMock(),
        instances={},
    )
    service._channel_manager.is_running.return_value = True
    service.apply = AsyncMock()

    instance = SimpleNamespace(channel_names=[])
    record = SimpleNamespace(
        channels='[{"type":"handoff","name":"handoff"}]',
    )

    await service.start_all_for_workspace("demo", record, instance)

    service.apply.assert_not_awaited()
    assert instance.channel_names == ["demo:handoff"]
