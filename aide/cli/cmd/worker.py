"""Worker command — task worker pool with optional gateway connection."""

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from intent_claw.models.runtime import BootstrapWorkspaceContext as WorkspaceContext


def worker_command(
    workspace: str,
    *,
    max_threads: int = 5,
    message: str = "",
    host: str = "",
    port: int = 0,
    sandbox: str | None = None,
    workspace_name: str = "",
    gateway: str = "",
) -> None:
    """Start a task worker that executes queued tasks concurrently."""
    asyncio.run(_worker_pool_loop(
        workspace,
        max_threads=max_threads,
        message=message,
        host=host,
        port=port,
        sandbox=sandbox,
        workspace_name=workspace_name,
        gateway=gateway,
    ))


async def _worker_pool_loop(
    workspace_ref: str,
    *,
    max_threads: int = 5,
    message: str = "",
    host: str = "",
    port: int = 0,
    sandbox: str | None = None,
    workspace_name: str = "",
    gateway: str = "",
) -> None:
    from intent_config import ConfigManager

    cm = ConfigManager()
    config = cm.config
    if sandbox is not None:
        from aide.cli.cmd.sandbox_options import apply_sandbox_config
        apply_sandbox_config(config.claw.sandbox, sandbox)

    if config.claw.sandbox.enabled:
        await _run_sandboxed_worker(
            workspace_ref,
            workspace_name=workspace_name,
            max_threads=max_threads,
            message=message,
            host=host,
            port=port,
            config_manager=cm,
            gateway=gateway,
        )
        return

    from aide.cli.cmd._bootstrap import SingleWorkspaceRuntime

    config.claw.task_pool.max_concurrent = max(1, max_threads)
    runtime = SingleWorkspaceRuntime.bootstrap(workspace_ref)
    if host or port:
        runtime.configure_live_services(
            title="aide worker",
            enable_worker_registry=False,
        )
    ctx = await runtime.start(
        host=host,
        port=port or None,
        live_services=bool(host or port),
        workspace_name=workspace_name,
    )

    print(f"aide worker | workspace: {ctx.workspace_name} | threads: {max_threads}")
    if ctx.config_root:
        print(f"  project: {ctx.data_root.parent if ctx.config_root else ctx.data_root}")
    if gateway:
        print(f"  gateway: {gateway}")
    if host or port:
        print(f"  api: http://{host}:{port}")

    background_tasks: list[asyncio.Task] = []

    # Gateway connection — worker registers with gateway via WebSocket
    if gateway:
        from intent_claw.worker.client import GatewayLink

        pool = ctx.workspace_manager.get_worker_pool(ctx.workspace_name)

        async def _on_execute(payload: dict) -> dict:
            from intent_claw.models.execution import ExecutionRequest
            request = ExecutionRequest.model_validate(payload.get("request", {}))
            wait = payload.get("wait", True)
            common = {
                "workspace": ctx.workspace_name,
                "wait": wait,
                "queue_timeout": payload.get("queue_timeout"),
                "execution_timeout": payload.get("execution_timeout"),
            }
            if payload.get("as_input"):
                result = await ctx.gateway.submit_input(
                    request,
                    publish_event=bool(payload.get("publish_event", True)),
                    **common,
                )
            else:
                result = await ctx.gateway.deliver(request, **common)
            return {"response": result.model_dump(mode="json") if result else None}

        async def _on_pool_status(_: dict) -> dict:
            if pool is None:
                return {}
            stats = pool.get_stats()
            return {
                "state": stats.state,
                "max_concurrent": stats.max_concurrent,
                "active": stats.active,
                "pending": stats.pending,
                "suspended": stats.suspended,
                "completed": stats.completed,
                "failed": stats.failed,
                "available": stats.available,
                "total_submitted": stats.total_submitted,
            }

        async def _on_pool_list(payload: dict) -> list:
            if pool is None:
                return []
            from intent_claw.models.task import PoolItemInfo
            items = pool.list_items(
                status=payload.get("status") or None,
                limit=payload.get("limit", 20),
            )
            return [PoolItemInfo(
                item_id=i.id, task_id=i.task_id, task_name=i.task_name,
                status=i.status, priority=i.priority, source_data=i.source_data,
                session_id=i.session_id or "", error=i.error or "",
                submitted_at=i.submitted_at,
                started_at=i.started_at or "", completed_at=i.completed_at or "",
            ).model_dump(mode="json") for i in items]

        async def _on_pool_submit(payload: dict) -> dict:
            if pool is None:
                return {"ok": False, "id": "", "detail": "No worker pool"}
            from intent_claw.task.manager import TaskManager
            tm = TaskManager(
                ctx.gateway,
                workspace_name=ctx.workspace_name,
                config_root=ctx.config_root,
                data_root=ctx.data_root,
            )
            task_name = payload.get("task_name", "")
            task = tm.get_by_name(task_name)
            if task is None:
                return {"ok": False, "id": "", "detail": f"Task '{task_name}' not found"}
            resolved_session_id = pool.resolve_target_session_id(task)
            item_id = pool.submit(
                task_id=task.id, task_name=task.name,
                source_data=payload.get("source_data", ""),
                trigger="remote", priority=payload.get("priority", 0),
                resolved_session_id=resolved_session_id,
            )
            return {"ok": True, "id": item_id, "detail": "Submitted"}

        async def _on_pool_cancel(payload: dict) -> dict:
            if pool is None:
                return {"ok": False, "id": "", "detail": "No worker pool"}
            item_id = payload.get("item_id", "")
            cancelled = pool.cancel(item_id)
            return {"ok": cancelled, "id": item_id, "detail": "Cancelled" if cancelled else "Cannot cancel"}

        async def _on_config_reload(_: dict) -> dict:
            from intent_config import ConfigManager
            fresh = ConfigManager().load_config()
            ctx.workspace_manager.update_config(fresh)
            return {"ok": True}

        link = GatewayLink(
            gateway_url=gateway,
            workspace=ctx.workspace_name,
            event_bus=ctx.event_bus,
            on_execute=_on_execute,
            on_pool_status=_on_pool_status,
            on_pool_list=_on_pool_list,
            on_pool_submit=_on_pool_submit,
            on_pool_cancel=_on_pool_cancel,
            on_config_reload=_on_config_reload,
        )
        background_tasks.append(
            asyncio.create_task(link.connect_and_serve(max_retries=10), name="gateway-link"),
        )

    # HTTP server (optional, for direct access / health checks)
    server = None
    if host or port:
        import uvicorn
        server = uvicorn.Server(uvicorn.Config(runtime.fastapi_app, host=host, port=port))
        background_tasks.append(
            asyncio.create_task(server.serve(), name="http-server"),
        )

    if not background_tasks:
        background_tasks.append(
            asyncio.create_task(asyncio.Event().wait(), name="worker-idle"),
        )

    # Coordinator session: dispatch message via __default__ task
    if message:
        print("  coordinator: dispatching prompt to __default__ task\n")
        try:
            await _run_coordinator(ctx, message)
        except Exception as exc:
            print(f"\nCoordinator error: {exc}")
        finally:
            print("\nCoordinator finished. Shutting down...")
            for t in background_tasks:
                t.cancel()
            if server is not None:
                server.should_exit = True
            await runtime.shutdown()
            print("Worker stopped.")
        return

    # Daemon mode
    print("Waiting for tasks... (Ctrl+C to stop)\n")
    try:
        await asyncio.gather(*background_tasks)
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        print("\nShutting down...")
        for t in background_tasks:
            t.cancel()
        if server is not None:
            server.should_exit = True
        await runtime.shutdown()
        print("Worker stopped.")


async def _run_coordinator(ctx: 'WorkspaceContext', message: str) -> None:
    from intent_claw.models.execution import ExecutionRequest
    request = ExecutionRequest(
        source="worker:coordinator",
        channel="task",
        session_id="worker:coordinator",
        content=message,
        publish_outbound=False,
        metadata={"trigger": "worker"},
    )
    response = await ctx.gateway.deliver(request, workspace=ctx.workspace_name, wait=True)
    if response is not None:
        print(f"\nCoordinator result:\n{response}\n")


async def _run_sandboxed_worker(
    workspace_ref: str,
    *,
    workspace_name: str = "",
    max_threads: int,
    message: str,
    host: str,
    port: int,
    config_manager,
    gateway: str = "",
) -> None:
    from aide.cli.cmd._bootstrap import ensure_workspace_registered, init_platform
    from intent_claw.sandbox.worker import DockerWorkerSandbox
    from intent_claw.workspace.runtime import sandbox_config_for_workspace

    config = config_manager.config
    pctx = init_platform(need_executor=False)
    workspace_name, project_root = ensure_workspace_registered(
        workspace_ref, pctx.workspace_manager, workspace_name=workspace_name,
    )
    data_root = Path(config.claw.sandbox.global_data_root or config.claw.data_root).expanduser()
    data_root.mkdir(parents=True, exist_ok=True)

    sandbox_cfg = sandbox_config_for_workspace(config)
    sandbox_cfg.global_data_root = str(data_root)
    runner = DockerWorkerSandbox(config_path=config_manager.config_path)

    print(f"aide worker sandbox | workspace: {workspace_name}")
    print(f"  project: {project_root}")
    if gateway:
        print(f"  gateway: {gateway}")
    print()

    code = await runner.run_worker(
        workspace=project_root,
        workspace_name=workspace_name,
        data_root=data_root,
        runtime_config=config,
        sandbox_config=sandbox_cfg,
        max_threads=max_threads,
        message=message,
        host=host,
        port=port,
        gateway=gateway,
    )
    if code != 0:
        raise RuntimeError(f"sandboxed worker exited with code {code}")
