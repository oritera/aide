from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from intent_config import AideConfig


@pytest.mark.asyncio
async def test_gateway_loop_auto_starts_ioa_and_stops_managed_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aide.cli.cmd.gateway import _gateway_loop

    managed_ioa = SimpleNamespace(stop=AsyncMock())
    ensure_calls: list[object] = []

    async def fake_ensure(config):
        ensure_calls.append(config)
        return managed_ioa

    channel_manager = SimpleNamespace(
        start_all=AsyncMock(return_value=None),
        stop_all=AsyncMock(return_value=None),
    )
    connector_manager = SimpleNamespace(
        start=AsyncMock(return_value=None),
        stop=AsyncMock(return_value=None),
    )
    workspace_manager = SimpleNamespace(
        set_runtime_mode=MagicMock(),
        start=AsyncMock(return_value=None),
        stop=AsyncMock(return_value=None),
        set_runtime_project_root=MagicMock(),
        get_workspace=MagicMock(return_value=None),
        get_runtime_state=MagicMock(return_value=None),
        resolve_config_root=MagicMock(return_value=None),
        resource_root=MagicMock(),
    )
    cron = SimpleNamespace(
        start=AsyncMock(return_value=None),
        stop=AsyncMock(return_value=None),
    )
    gateway = MagicMock()
    executor = SimpleNamespace(disconnect=AsyncMock(return_value=None))
    config = AideConfig(claw={"ioa": {"base_url": "http://127.0.0.1:19100"}})
    pctx = SimpleNamespace(
        config=config,
        executor=executor,
        cron_scheduler=cron,
        gateway=gateway,
        workspace_manager=workspace_manager,
    )
    live_services = SimpleNamespace(
        channel_manager=channel_manager,
        connector_manager=connector_manager,
        fastapi_app=SimpleNamespace(),
    )

    monkeypatch.setattr("aide.cli.cmd._bootstrap.init_platform", lambda *args, **kwargs: pctx)
    monkeypatch.setattr(
        "aide.cli.cmd._bootstrap.configure_live_runtime_services",
        lambda *args, **kwargs: live_services,
    )
    monkeypatch.setattr(
        "intent_claw.ioa.autostart.ensure_local_ioa_running",
        fake_ensure,
    )

    class _FakeServer:
        def __init__(self, config) -> None:
            self.config = config
            self.should_exit = False
            self.serve = AsyncMock(return_value=None)

    monkeypatch.setattr("uvicorn.Server", _FakeServer)

    await _gateway_loop("127.0.0.1", 8000)

    assert ensure_calls == [config.claw.ioa]
    managed_ioa.stop.assert_awaited_once()
    workspace_manager.set_runtime_mode.assert_called_once_with(
        "gateway",
        host="127.0.0.1",
        port=8000,
    )
    executor.disconnect.assert_awaited_once()
