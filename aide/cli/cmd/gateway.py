"""Gateway command — multi-workspace FastAPI + cron gateway."""

import asyncio
from typing import TYPE_CHECKING

from intent_claw.models.execution import ExecutionRequest

if TYPE_CHECKING:
    from intent_core.executor.base import Executor


def gateway_command(workspace: str, host: str, port: int) -> None:
    from aide.cli.cmd._workspace import auto_detect_workspace
    workspace = auto_detect_workspace(workspace)
    asyncio.run(_gateway_loop(host, port, default_workspace=workspace or ""))


async def _gateway_loop(
    host: str, port: int,
    *, executor: 'Executor | None' = None,
    default_workspace: str = "",
) -> None:
    import uvicorn
    from pathlib import Path
    from aide.cli.cmd._bootstrap import (
        configure_live_runtime_services,
        ensure_workspace_registered,
        init_platform,
    )
    from intent_claw.ioa.autostart import ensure_local_ioa_running

    pctx = init_platform(None, executor=executor)
    executor = pctx.executor
    cron = pctx.cron_scheduler
    gateway = pctx.gateway
    workspace_manager = pctx.workspace_manager
    workspace_manager.set_runtime_mode("gateway", host=host, port=port)
    managed_ioa = await ensure_local_ioa_running(pctx.config.claw.ioa)

    if default_workspace:
        ref_path = Path(default_workspace).expanduser()
        preferred_name = ""
        if ref_path.exists():
            project_root = workspace_manager._normalize_workspace_project_root(ref_path)
            if workspace_manager.get_workspace(project_root.name) is not None:
                preferred_name = project_root.name
        workspace_name, project_root = ensure_workspace_registered(
            default_workspace,
            workspace_manager,
            workspace_name=preferred_name,
        )
        workspace_manager.set_runtime_project_root(workspace_name, project_root)
        gateway.set_default_workspace(workspace_name)
    services = configure_live_runtime_services(
        pctx,
        include_global_channels=True,
        title="intent-claw gateway",
    )
    channel_manager = services.channel_manager
    connector_manager = services.connector_manager
    fastapi_app = services.fastapi_app
    server = uvicorn.Server(uvicorn.Config(fastapi_app, host=host, port=port))
    await cron.start()
    await workspace_manager.start()
    await connector_manager.start()

    tasks = [
        asyncio.create_task(channel_manager.start_all()),
        asyncio.create_task(server.serve()),
    ]

    try:
        await asyncio.gather(*tasks)
    finally:
        await connector_manager.stop()
        await workspace_manager.stop()
        await cron.stop()
        server.should_exit = True
        for t in tasks:
            t.cancel()
        await channel_manager.stop_all()
        if managed_ioa is not None:
            await managed_ioa.stop()
        await executor.disconnect()
        print("\nGoodbye.")
