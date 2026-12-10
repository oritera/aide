"""WorkspaceLifecycle — instance creation, destruction, executor management, runtime state."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, SkipValidation, ValidationError

from intent_claw.models.workspace import (
    WorkspaceRuntimeMode,
    WorkspaceRuntimeState,
    WorkspaceStatus,
)
from intent_claw.workspace.layout import (
    ensure_workspace_layout,
    migrate_workspace_layout,
)
from intent_claw.workspace.runtime import is_sandbox_worker_child

if TYPE_CHECKING:
    from intent_claw.agent.loop import AgentLoop
    from intent_config import AideConfig
    from intent_core.executor.base import Executor
    from intent_core.runtime.event import EventBus
    from intent_claw.scheduler import SessionScheduler
    from intent_claw.workspace.store import WorkspaceRecord

log = logging.getLogger(__name__)


class WorkspaceInstance(BaseModel):
    """Runtime context for a workspace managed by this process.

    In gateway mode: only name + workspace_path are set (worker is a subprocess).
    In worker mode: full runtime state (agent_loop, scheduler, etc.) is populated.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    workspace_path: Path
    agent_loop: SkipValidation[object | None] = None
    scheduler: SkipValidation[object | None] = None
    event_handlers: list[Callable[[BaseModel], None]] = Field(default_factory=list)
    recorder: SkipValidation[object | None] = None
    channel_names: list[str] = Field(default_factory=list)
    mcp_server: SkipValidation[object | None] = None
    mcp_url: str = ""


class WorkspaceLifecycle:
    """Handles workspace instance creation, destruction, executor management, and runtime state."""

    def __init__(self, mgr: object) -> None:
        self._mgr = mgr

    # ── Config refresh ─────────────────────────────────────────────────

    def apply_config_update(self, config: "AideConfig") -> None:
        mgr = self._mgr
        previous_executor = mgr._executor
        mgr._config = config
        mgr._skill_registry = None
        mgr._skill_registry_ready = False

        if previous_executor is not None:
            refreshed = self._resolve_executor_template(
                previous_executor,
                rebuild_from_config=True,
            )
            refreshed.event_bus = mgr._event_bus
            mgr._executor = refreshed

    async def update_config_async(self, config: "AideConfig") -> None:
        self.apply_config_update(config)
        await self._refresh_instances_after_config_update()

    def update_config(self, config: "AideConfig") -> None:
        self.apply_config_update(config)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._refresh_instances_from_bound_loops()
            return

        task = loop.create_task(self._refresh_instances_after_config_update())
        task.add_done_callback(self._log_background_refresh_failure)

    async def _refresh_instances_after_config_update(self) -> None:
        mgr = self._mgr
        for instance in mgr._instances.values():
            if instance.agent_loop is not None:
                await self._refresh_instance_config_async(instance)
            elif self._is_gateway_mode():
                await self._signal_worker_config_reload(instance.name)

    async def _signal_worker_config_reload(self, workspace: str) -> None:
        """Signal a remote worker to reload its config via WS."""
        mgr = self._mgr
        if mgr._gateway is None:
            return
        registry = getattr(mgr._gateway, "_registry", None)
        if registry is None:
            return
        try:
            from intent_claw.worker.proxy import WorkerProxy

            proxy = WorkerProxy(workspace, registry)
            await proxy.reload_config()
            log.info("Signaled config reload for worker '%s'", workspace)
        except Exception as exc:
            log.warning("Failed to signal config reload for '%s': %s", workspace, exc)

    @staticmethod
    def _log_background_refresh_failure(task: asyncio.Task[None]) -> None:
        try:
            task.result()
        except Exception:
            log.warning("Background workspace config refresh failed", exc_info=True)

    def _refresh_instances_from_bound_loops(self) -> None:
        for instance in self._mgr._instances.values():
            if instance.agent_loop is None:
                continue
            loop = instance.scheduler.bound_loop
            if loop is None or loop.is_closed():
                log.warning(
                    "Skipping config refresh for workspace '%s': no active event loop is bound",
                    instance.name,
                )
                continue
            asyncio.run_coroutine_threadsafe(
                self._refresh_instance_config_async(instance),
                loop,
            ).result()

    # ── Lifecycle ──────────────────────────────────────────────────────

    def _is_gateway_mode(self) -> bool:
        """True when running as a gateway with a worker registry (not a worker itself)."""
        mgr = self._mgr
        return (
            mgr._gateway is not None
            and getattr(mgr._gateway, "_registry", None) is not None
        )

    async def start_workspace(self, name: str) -> WorkspaceStatus:
        mgr = self._mgr
        if name in mgr._instances:
            ioa_ready = await self._ensure_workspace_ioa_bootstrap(name)
            if ioa_ready:
                mgr._channels.ensure_handoff_config(name)
            await self._start_workspace_channels(name)
            return mgr.get_status(name)

        record = mgr._store.get(name)
        if record is None:
            raise ValueError(f"Workspace '{name}' not found")

        if self._is_gateway_mode():
            if record.sandbox_enabled:
                await self._start_sandboxed_workspace(name, record)
            else:
                await self._start_worker_subprocess(name, record)
        elif record.sandbox_enabled and not is_sandbox_worker_child():
            await self._start_sandboxed_workspace(name, record)
        else:
            await self._start_local_workspace(name, record)

        mgr._store.set_enabled(name, True)
        self._write_runtime_state(name)
        ioa_ready = await self._ensure_workspace_ioa_bootstrap(name)
        if ioa_ready:
            mgr._channels.ensure_handoff_config(name)
        await self._start_workspace_channels(name)
        return mgr.get_status(name)

    async def _start_worker_subprocess(
        self, name: str, record: "WorkspaceRecord"
    ) -> None:
        """Spawn a local worker subprocess that connects back to this gateway.

        Uses the same config file as the gateway (passed via AIDE_CONFIG_FILE env).
        """
        import sys

        mgr = self._mgr
        project_root = mgr._get_project_root_from_record(record)
        config_root, data_root = mgr._ensure_workspace_roots(record)
        mgr._ensure_workspace_identity(record)
        mgr.sync_workspace_resources(name)
        self._ensure_cli_tools_on_path(project_root)

        gw_url = mgr.gateway_url
        if not gw_url:
            raise RuntimeError(
                f"Cannot start worker for '{name}': gateway URL unknown. "
                "Set runtime mode with host/port first."
            )

        max_threads = self._worker_pool_max_concurrent()
        http_url = gw_url.replace("ws://", "http://").replace("wss://", "https://")

        cmd = [
            sys.executable,
            "-m",
            "aide",
            "worker",
            "--workspace",
            str(project_root),
            "--workspace-name",
            name,
            "--thread",
            str(max_threads),
            "--gateway",
            http_url,
        ]

        # Pass config file explicitly so worker reads the same config as gateway
        env = os.environ.copy()
        if mgr._config_path is not None:
            env["AIDE_CONFIG_FILE"] = str(mgr._config_path)

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        mgr._worker_processes[name] = proc

        instance = WorkspaceInstance(name=name, workspace_path=data_root)
        mgr._instances[name] = instance
        log.info(
            "Local worker started for '%s' (pid=%d, gateway=%s)",
            name,
            proc.pid,
            gw_url,
        )

    async def _start_local_workspace(
        self, name: str, record: "WorkspaceRecord"
    ) -> None:
        mgr = self._mgr
        instance = await self._create_local_instance(name, record)
        mgr._instances[name] = instance

        if self._should_start_host_worker_pool(record):
            worker_pool = self._create_worker_pool(name)
            if worker_pool is not None:
                mgr._worker_pools[name] = worker_pool
                mgr._worker_pool_tasks[name] = asyncio.create_task(
                    worker_pool.start(),
                    name=f"worker-pool:{name}",
                )

        if mgr._gateway:
            from intent_claw.workspace.binding_store import BindingStore
            from intent_claw.models.ingress import ChannelBinding

            binding_store = BindingStore()
            binding_records = binding_store.list_by_workspace(name)
            bindings = [
                ChannelBinding(channel=rec.channel, session_id=rec.session_id)
                for rec in binding_records
            ]
            if bindings:
                mgr._gateway.register_bindings(name, bindings)

    async def _start_workspace_channels(self, name: str) -> None:
        mgr = self._mgr
        instance = mgr._instances.get(name)
        record = mgr._store.get(name)
        if instance is None or record is None:
            return
        await mgr._channels.start_all_for_workspace(name, record, instance)

    async def _start_sandboxed_workspace(
        self, name: str, record: "WorkspaceRecord"
    ) -> None:
        from intent_claw.sandbox.worker import DockerWorkerSandbox
        from intent_claw.workspace.runtime import sandbox_config_for_workspace

        mgr = self._mgr
        project_root = mgr._get_project_root_from_record(record)
        config_root, data_root = mgr._ensure_workspace_roots(record)
        mgr._ensure_workspace_identity(record)
        mgr.sync_workspace_resources(name)
        self._ensure_cli_tools_on_path(project_root)

        gw_url = mgr.gateway_url
        if not gw_url:
            raise RuntimeError(
                f"Cannot start sandboxed workspace '{name}': gateway URL unknown. "
                "Set runtime mode with host/port first."
            )

        sandbox_cfg = sandbox_config_for_workspace(
            mgr._config,
            image_override=record.sandbox_image,
        )
        runner = DockerWorkerSandbox(config_path=mgr._config_path)
        max_threads = self._worker_pool_max_concurrent()

        cid = runner.container_id(project_root, sandbox_cfg)
        cmd = runner.docker_run_cmd(
            container_id=cid,
            image=await runner.build_image(sandbox_cfg),
            workspace=project_root,
            workspace_name=name,
            data_root=self._sandbox_data_root(),
            runtime_config=mgr._config,
            sandbox_config=sandbox_cfg,
            max_threads=max_threads,
            gateway=gw_url,
        )

        detached_cmd = runner.as_detached(cmd)
        proc = await asyncio.create_subprocess_exec(
            "docker",
            "rm",
            "-f",
            cid,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await proc.wait()
        proc = await asyncio.create_subprocess_exec(
            "docker",
            *detached_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"Sandboxed worker failed to start: {stderr.decode()}")

        instance = WorkspaceInstance(name=name, workspace_path=data_root)
        mgr._instances[name] = instance
        log.info(
            "Sandboxed worker started for '%s' (container=%s, gateway=%s)",
            name,
            cid,
            gw_url,
        )

    async def _ensure_workspace_ioa_bootstrap(self, name: str) -> bool:
        base_url = self._workspace_ioa_base_url(name)
        if not base_url:
            return False

        from intent_claw.ioa.client import IOAClient
        from intent_claw.ioa.runtime import (
            ensure_workspace_ioa_space,
            ioa_access_key_from_config,
        )
        from intent_claw.ioa.task_identity import (
            ensure_task_ioa_node,
            ensure_workspace_handoff_ioa_node,
            ensure_workspace_human_ioa_node,
        )
        from intent_claw.task.store import TaskStore

        access_key = ioa_access_key_from_config(self._mgr.config) if self._mgr else ""
        if not access_key:
            log.warning(
                "Workspace '%s' IOA bootstrap skipped: access key is not configured",
                name,
            )
            return False

        client = IOAClient(base_url, timeout=1.0, access_key=access_key)
        try:
            human_node_id, human_token = await ensure_workspace_human_ioa_node(
                base_url,
                access_key,
                name,
            )
            client.set_identity(human_node_id, human_token)
            await ensure_workspace_ioa_space(client, name)

            handoff_node_id, handoff_token = await ensure_workspace_handoff_ioa_node(
                base_url,
                access_key,
                name,
            )
            client.set_identity(handoff_node_id, handoff_token)
            await ensure_workspace_ioa_space(client, name)

            for task in TaskStore().list_by_workspace(name):
                task_node_id, task_token = await ensure_task_ioa_node(
                    base_url,
                    access_key,
                    name,
                    task.id,
                )
                client.set_identity(task_node_id, task_token)
                await ensure_workspace_ioa_space(client, name)
            return True
        except Exception as exc:
            log.warning(
                "Workspace '%s' IOA bootstrap skipped: %s",
                name,
                exc,
            )
            return False
        finally:
            await client.close()

    def _workspace_ioa_base_url(self, name: str) -> str:
        mgr = self._mgr
        runtime = mgr._runtime_state
        if (
            runtime is not None
            and runtime.mode == WorkspaceRuntimeMode.IOA
            and runtime.port
        ):
            return f"http://{self._ioa_client_host(runtime.host)}:{runtime.port}"

        from intent_claw.ioa.runtime import ioa_base_url_from_config

        return ioa_base_url_from_config(mgr._config)

    @staticmethod
    def _ioa_client_host(host: str) -> str:
        value = (host or "").strip()
        if value in {"", "0.0.0.0", "::", "[::]"}:
            return "127.0.0.1"
        if ":" in value and not (value.startswith("[") and value.endswith("]")):
            return f"[{value}]"
        return value

    async def stop_workspace(self, name: str) -> WorkspaceStatus:
        mgr = self._mgr
        if mgr._gateway:
            mgr._gateway.unregister_bindings(name)

        mgr._clear_workspace_task_cron(name)
        await mgr._channels.stop_all_for_workspace(name)
        await self._stop_instance(name)
        mgr._store.set_enabled(name, False)
        return mgr.get_status(name)

    async def ensure_started(self, name: str) -> "SessionScheduler":
        """Ensure workspace is started and return its scheduler.

        Only valid in worker mode (in-process execution). In gateway mode,
        workspaces are managed by subprocess workers — use WorkerProxy instead.
        """
        mgr = self._mgr
        if name in mgr._instances:
            scheduler = mgr._instances[name].scheduler
            if scheduler is None:
                raise RuntimeError(
                    f"Workspace '{name}' is managed by a remote worker; "
                    "ensure_started is only valid in-process."
                )
            try:
                scheduler.ensure_current_loop()
            except RuntimeError as exc:
                if "bound to a different event loop" not in str(exc):
                    raise
                await scheduler.shutdown()
            return scheduler
        await self.start_workspace(name)
        scheduler = mgr._instances[name].scheduler
        if scheduler is None:
            raise RuntimeError(
                f"Workspace '{name}' started as subprocess worker; no local scheduler"
            )
        return scheduler

    async def start_all(self) -> None:
        mgr = self._mgr
        for record in mgr._store.list_all():
            if record.enabled:
                try:
                    await self.start_workspace(record.name)
                    log.info("Restored workspace: %s", record.name)
                except Exception as exc:
                    log.error("Failed to restore workspace '%s': %s", record.name, exc)
                    mgr._store.set_enabled(record.name, False)

    async def stop_all(self) -> None:
        mgr = self._mgr
        names = list(mgr._instances.keys())
        for name in names:
            try:
                await self._stop_instance(name)
            except Exception as exc:
                log.error("Error stopping workspace '%s': %s", name, exc)
        mgr.clear_runtime_mode()

    # ── Instance management ────────────────────────────────────────────

    async def _create_local_instance(
        self,
        name: str,
        record: "WorkspaceRecord",
    ) -> WorkspaceInstance:
        mgr = self._mgr
        config_root = mgr._config_root_from_record(record)
        data_root = mgr._resolve_data_root_from_record(record)
        project_root = mgr._get_project_root_from_record(record)
        self._ensure_config_dirs(config_root)
        self._ensure_data_dirs(data_root)
        self._ensure_cli_tools_on_path(project_root)

        from intent_claw.session.index_sink import SessionIndexSink
        from intent_claw.store import init_workspace_db

        init_workspace_db(data_root)
        mgr._bootstrap_workspace_tasks(name, config_root)

        agent_loop = self._create_agent_loop(
            data_root,
            config_root=config_root,
            workspace_name=name,
            executor_name=record.executor,
        )

        from intent_claw.scheduler import SessionScheduler as _WE

        scheduler = _WE(name, agent_loop, mgr)
        agent_loop.tools.set_scheduler(scheduler)

        mcp_server = None
        mcp_url = ""
        try:
            mcp_server, mcp_url = await self._start_workspace_mcp_server(agent_loop)
            agent_loop.executor.bind_runtime(mcp_url=mcp_url)
            log.info("MCP server started for workspace '%s': %s", name, mcp_url)
        except Exception as exc:
            log.warning("Workspace '%s' starting without MCP server: %s", name, exc)

        recorder = None
        if mgr._event_bus is not None:
            try:
                from intent_core.tracing.record import Recorder
                from intent_claw.session.index_sink import SessionIndexSink

                index_sink = SessionIndexSink(data_root)
                agent_loop.bind_event_bus(mgr._event_bus)
                recorder = Recorder(
                    session_id="",
                    graph_name="workspace",
                    sinks=[index_sink],
                    metadata={"workspace_name": name},
                    context_bus=agent_loop.context_bus,
                    session_manager=agent_loop.sessions,
                )
                recorder.attach(mgr._event_bus)
                recorder.start()
                index_sink._context_bus = agent_loop._context_bus
            except Exception as exc:
                log.warning("Failed to start recorder for %s: %s", name, exc)

        instance = WorkspaceInstance(
            name=name,
            workspace_path=data_root,
            agent_loop=agent_loop,
            scheduler=scheduler,
            recorder=recorder,
            mcp_server=mcp_server,
            mcp_url=mcp_url,
        )
        scheduler.start_loop()
        return instance

    def _create_agent_loop(
        self,
        ws_path: Path,
        *,
        config_root: Path | None = None,
        scheduler: "SessionScheduler | None" = None,
        workspace_name: str = "",
        executor_name: str = "",
    ) -> "AgentLoop":
        from intent_claw.agent.loop import AgentLoop as _AgentLoop

        mgr = self._mgr
        config_copy = self._workspace_runtime_config(ws_path)
        executor = self._create_executor_for_workspace(executor_name)
        executor.bind_runtime(workspace=ws_path, workspace_name=workspace_name)
        return _AgentLoop(
            config=config_copy,
            executor=executor,
            workspace=ws_path,
            config_root=config_root,
            event_bus=mgr._event_bus,
            workspace_manager=mgr,
            scheduler=scheduler,
            workspace_name=workspace_name,
        )

    def create_sub_agent_loop(
        self,
        ws_path: Path,
        *,
        config_root: Path | None = None,
        scheduler: "SessionScheduler | None" = None,
    ) -> "AgentLoop":
        return self._create_agent_loop(
            ws_path, config_root=config_root, scheduler=scheduler
        )

    def _create_executor_for_workspace(self, executor_name: str = "") -> "Executor":
        name = (executor_name or "").strip()
        if not name or name == "default":
            return self._clone_executor()

        from intent_core.executor.factory import create_executor_from_config

        return create_executor_from_config(
            self._mgr._config,
            executor_name=name,
            event_bus=self._mgr._event_bus,
        )

    def _clone_executor(self) -> "Executor":
        mgr = self._mgr
        if mgr._executor is None:
            raise RuntimeError(
                "No default executor available — either pass executor= to "
                "WorkspaceManager or set an executor name on the workspace"
            )
        return mgr._executor.clone()

    def _resolve_executor_template(
        self,
        previous: "Executor",
        *,
        rebuild_from_config: bool,
    ) -> "Executor":
        mgr = self._mgr
        if rebuild_from_config:
            try:
                from intent_core.executor.factory import create_executor_from_config

                infra_paths = list(previous.infra_paths)
                provider_name = (
                    mgr._config.providers["default"].provider.strip().lower()
                )
                if provider_name == "codex" and not infra_paths:
                    from intent_claw.paths import default_codex_infra_paths

                    infra_paths = default_codex_infra_paths()

                return create_executor_from_config(
                    mgr._config,
                    event_bus=mgr._event_bus,
                    infra_paths=infra_paths or None,
                )
            except Exception as exc:
                log.error(
                    "Failed to rebuild template executor from config: %s",
                    exc,
                    exc_info=True,
                )
                raise RuntimeError(
                    f"Executor rebuild failed for workspace refresh: {exc}"
                ) from exc

        template = mgr._executor or previous
        try:
            return template.clone()
        except Exception as exc:
            log.error(
                "Executor clone failed for workspace refresh: %s", exc, exc_info=True
            )
            raise RuntimeError(
                f"Executor clone failed for workspace refresh: {exc}"
            ) from exc

    def _refresh_instance_config(self, instance: WorkspaceInstance) -> None:
        mgr = self._mgr
        runtime_config = self._workspace_runtime_config(instance.workspace_path)
        agent_loop = instance.agent_loop
        previous_executor = agent_loop.executor

        agent_loop.config = runtime_config
        agent_loop.context_builder.config = runtime_config
        agent_loop.memory_loader.min_relevance = (
            runtime_config.claw.memory.min_relevance
        )
        agent_loop.memory_loader.max_entries = (
            runtime_config.claw.memory.max_recall_entries
        )

        try:
            agent_loop.tools._registry = agent_loop.tools._build_filtered_registry(
                runtime_config,
                agent_loop.tools._base_registry,
                agent_loop.tools._enabled_toolsets,
            )
            agent_loop.tools._active_toolsets = agent_loop.tools._registry_toolsets(
                agent_loop.tools._registry
            )
        except Exception as exc:
            log.debug("Failed to refresh tool registry for %s: %s", instance.name, exc)

        refreshed_executor = self._resolve_executor_template(
            previous_executor,
            rebuild_from_config=False,
        )
        refreshed_executor.bind_runtime(
            workspace=instance.workspace_path,
            workspace_name=instance.name,
            mcp_url=instance.mcp_url,
        )
        refreshed_executor.event_bus = previous_executor.event_bus
        agent_loop.executor = refreshed_executor

    async def _refresh_instance_config_async(self, instance: WorkspaceInstance) -> None:
        self._refresh_instance_config(instance)
        await instance.agent_loop.reset_session_executors()
        await self._refresh_instance_mcp_server(instance)

    async def _refresh_instance_mcp_server(self, instance: WorkspaceInstance) -> None:
        previous = instance.mcp_server
        try:
            server, url = await self._start_workspace_mcp_server(instance.agent_loop)
            instance.mcp_server = server
            instance.mcp_url = url
            instance.agent_loop.executor.bind_runtime(mcp_url=url)
            log.info("MCP server refreshed for workspace '%s': %s", instance.name, url)
        except Exception as exc:
            log.warning(
                "Failed to refresh MCP server for workspace '%s': %s",
                instance.name,
                exc,
            )
            return
        if previous is not None:
            try:
                await previous.stop()
            except Exception as exc:
                log.warning(
                    "Failed to stop old MCP server for '%s': %s", instance.name, exc
                )

    async def _start_workspace_mcp_server(
        self, agent_loop: "AgentLoop"
    ) -> tuple[object, str]:
        from intent_claw.workspace.mcp_server import WorkspaceMCPServer

        registry = agent_loop.tools.registry_for_template(None)
        server = WorkspaceMCPServer(
            tool_manager=agent_loop.tools,
            instance=agent_loop.tools.instance,
            registry=registry,
        )
        url = await server.start()
        return server, url

    async def _stop_instance(self, name: str) -> None:
        mgr = self._mgr

        # Terminate worker subprocess if one exists
        proc = mgr._worker_processes.pop(name, None)
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=10.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()

        instance = mgr._instances.get(name)
        if instance is None:
            mgr._worker_pools.pop(name, None)
            mgr._worker_pool_tasks.pop(name, None)
            self._clear_runtime_state(name)
            return

        pool = mgr._worker_pools.get(name)
        if pool is not None:
            try:
                await pool.drain_and_stop(timeout=120.0)
            except TimeoutError:
                log.warning(
                    "Timed out draining worker pool for workspace '%s'; aborting", name
                )
                try:
                    await pool.abort_and_stop(timeout=30.0)
                except TimeoutError:
                    log.warning(
                        "Timed out aborting worker pool for workspace '%s'", name
                    )
            finally:
                mgr._worker_pools.pop(name, None)
                pool_task = mgr._worker_pool_tasks.pop(name, None)
                if pool_task is not None:
                    if not pool_task.done():
                        pool_task.cancel()
                    try:
                        await pool_task
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        log.warning(
                            "Worker pool task failed for workspace '%s': %s", name, exc
                        )
        else:
            pool_task = mgr._worker_pool_tasks.pop(name, None)
            if pool_task is not None and not pool_task.done():
                pool_task.cancel()
                try:
                    await pool_task
                except asyncio.CancelledError:
                    pass

        instance = mgr._instances.pop(name, None)
        if instance is None:
            self._clear_runtime_state(name)
            return

        if instance.scheduler is not None:
            await instance.scheduler.shutdown()

        if mgr._event_bus is not None:
            for handler in instance.event_handlers:
                mgr._event_bus.unsubscribe_all(handler)

        if instance.recorder is not None:
            try:
                instance.recorder.stop()
            except Exception as exc:
                log.warning("Failed to stop recorder for workspace '%s': %s", name, exc)

        if instance.agent_loop is not None:
            try:
                await instance.agent_loop.cleanup()
            except Exception as exc:
                log.warning(
                    "Failed to cleanup agent loop for workspace '%s': %s", name, exc
                )

        if instance.mcp_server is not None:
            try:
                await instance.mcp_server.stop()
            except Exception as exc:
                log.warning(
                    "Failed to stop MCP server for workspace '%s': %s", name, exc
                )

        self._clear_runtime_state(name)

    # ── Runtime state persistence ──────────────────────────────────────

    def load_runtime_state(self, name: str) -> WorkspaceRuntimeState | None:
        mgr = self._mgr
        record = mgr._store.get(name)
        if record is None:
            return None
        from intent_claw.workspace.layout import workspace_layout

        path = workspace_layout(
            mgr._resolve_data_root_from_record(record)
        ).runtime_state_path
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            log.warning(
                "Failed to read runtime state for workspace '%s'", name, exc_info=True
            )
            return None
        if not isinstance(payload, dict):
            return None
        try:
            return WorkspaceRuntimeState.model_validate(payload)
        except ValidationError:
            log.warning("Invalid runtime state for workspace '%s'", name, exc_info=True)
            return None

    @staticmethod
    def runtime_pid_is_alive(runtime: WorkspaceRuntimeState | None) -> bool:
        if runtime is None or runtime.pid <= 0:
            return False
        if os.name == "nt":
            return WorkspaceLifecycle._windows_pid_is_alive(runtime.pid)
        try:
            os.kill(runtime.pid, 0)
        except (OSError, SystemError, ValueError):
            return False
        return True

    @staticmethod
    def _windows_pid_is_alive(pid: int) -> bool:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        process_query_limited_information = 0x1000
        still_active = 259
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == still_active
        finally:
            kernel32.CloseHandle(handle)

    def _write_runtime_state(self, name: str) -> None:
        mgr = self._mgr
        if mgr._runtime_state is None:
            return
        try:
            path = mgr.runtime_state_path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                mgr._runtime_state.model_dump_json(indent=2),
                encoding="utf-8",
            )
        except Exception:
            log.debug(
                "Failed to write runtime marker for workspace '%s'", name, exc_info=True
            )

    def _clear_runtime_state(self, name: str) -> None:
        try:
            self._mgr.runtime_state_path(name).unlink(missing_ok=True)
        except Exception:
            log.debug(
                "Failed to remove runtime marker for workspace '%s'",
                name,
                exc_info=True,
            )

    # ── Helpers ────────────────────────────────────────────────────────

    def _workspace_runtime_config(self, ws_path: Path) -> "AideConfig":
        config_copy = self._mgr._config.model_copy(deep=True)
        config_copy.claw.workspace = str(ws_path)
        return config_copy

    def _should_start_host_worker_pool(self, record: "WorkspaceRecord") -> bool:
        return not bool(record.sandbox_enabled) or is_sandbox_worker_child()

    def _worker_pool_max_concurrent(self) -> int:
        configured = self._mgr._config.claw.task_pool.max_concurrent
        return 5 if configured <= 0 else configured

    def _create_worker_pool(self, name: str) -> "WorkerPool | None":
        mgr = self._mgr
        if mgr._gateway is None:
            return None
        from intent_claw.task.worker import WorkerPool

        return WorkerPool(
            workspace=name,
            gateway=mgr._gateway,
            workspace_manager=mgr,
            max_concurrent=self._worker_pool_max_concurrent(),
        )

    def _sandbox_data_root(self) -> Path:
        claw_config = self._mgr._config.claw
        data_root = claw_config.sandbox.global_data_root or claw_config.data_root
        path = Path(data_root).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _ensure_config_dirs(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        for sub in ("skills", "patterns", "connectors", "tools", "prompts", "tasks"):
            (path / sub).mkdir(exist_ok=True)

    def _ensure_data_dirs(self, path: Path) -> None:
        ensure_workspace_layout(path)

    def _ensure_cli_tools_on_path(self, project_root: Path) -> None:
        cli_tools = self._mgr._config.claw.cli_tools or []
        for binary_name in cli_tools:
            if shutil.which(binary_name):
                continue
            candidates = self._candidate_cli_dirs(project_root, binary_name)
            if not candidates:
                continue
            cli_dir = str(candidates[0])
            current_path = os.environ.get("PATH", "")
            path_parts = [part for part in current_path.split(os.pathsep) if part]
            if cli_dir not in path_parts:
                os.environ["PATH"] = (
                    cli_dir
                    if not current_path
                    else f"{cli_dir}{os.pathsep}{current_path}"
                )
                log.info("Prepended %s CLI directory to PATH: %s", binary_name, cli_dir)

    @staticmethod
    def _candidate_cli_dirs(project_root: Path, binary_name: str) -> list[Path]:
        candidates: list[Path] = []
        seen: set[Path] = set()
        roots = [project_root, *list(project_root.parents)[:4]]
        for root in roots:
            for cli_path in (
                root / ".venv" / "Scripts" / f"{binary_name}.exe",
                root / ".venv" / "bin" / binary_name,
            ):
                cli_dir = cli_path.parent.resolve()
                if cli_path.is_file() and cli_dir not in seen:
                    seen.add(cli_dir)
                    candidates.append(cli_dir)
        return candidates
