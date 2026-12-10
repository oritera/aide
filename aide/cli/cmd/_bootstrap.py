"""Shared bootstrap for single-workspace CLI commands (chat, connector run)."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, SkipValidation

from intent_config.paths import AIDE_WORKSPACE_DIRNAME
from intent_claw.connector.manager import ConnectorManager
from intent_claw.ingress.channel_manager import ChannelManager
from intent_claw.ingress.store import ChannelStore
from intent_claw.models.runtime import BootstrapWorkspaceContext as WorkspaceContext, PlatformContext

if TYPE_CHECKING:
    from intent_core.executor.base import Executor

log = logging.getLogger(__name__)


class LiveRuntimeServices(BaseModel):
    """Optional live HTTP/runtime services attached to a single workspace."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    channel_manager: SkipValidation[ChannelManager]
    connector_manager: SkipValidation[ConnectorManager]
    fastapi_app: SkipValidation[FastAPI]
    channel_store: SkipValidation[ChannelStore]


def init_platform(
    model: str | None = None,
    *,
    executor: Executor | None = None,
    executor_name: str | None = None,
    need_executor: bool = True,
) -> PlatformContext:
    """Execute the full platform initialisation sequence.

    When *need_executor* is False the PydanticExecutor creation is skipped
    (CRUD commands don't need an LLM connection).

    *executor_name* selects a named entry from ``config.executors`` (e.g.
    ``"codex"``, ``"claude"``).  When provided, it takes precedence over the
    default ``providers.default`` config.  Individual workspaces may further override
    via their own ``executor`` field.
    """
    from intent_config import ConfigManager
    from intent_core.runtime.event import EventBus
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.store import engine_manager, init_global_db
    from intent_claw.workspace.manager import WorkspaceManager

    cm = ConfigManager()
    config = cm.config

    engine_manager.root = Path(config.claw.data_root).expanduser()
    init_global_db()

    if executor is None and need_executor:
        from intent_core.executor.factory import create_executor_from_config
        executor = create_executor_from_config(
            config,
            executor_name=executor_name,
            model=model,
            event_bus=None,  # set below
        )

    event_bus = EventBus()
    if executor is not None:
        executor.event_bus = event_bus
    cron = CronScheduler()
    workspace_manager = WorkspaceManager(
        config=config, executor=executor,
        event_bus=event_bus, cron_scheduler=cron,
        config_path=cm.config_path,
    )
    gateway = ExecutionGateway(workspace_manager)
    cron.bind(gateway)
    workspace_manager.set_gateway(gateway)
    return PlatformContext(
        config=config, config_manager=cm,
        executor=executor, event_bus=event_bus,
        cron_scheduler=cron, gateway=gateway, workspace_manager=workspace_manager,
    )


_WS_DIR_NAME = AIDE_WORKSPACE_DIRNAME


def _derive_workspace_name(ws_path: Path, mgr: 'WorkspaceManager') -> tuple[str, Path]:
    """Derive workspace name and project_root from filesystem path."""
    return mgr.derive_workspace_name(ws_path)


def ensure_workspace_registered(
    workspace_ref: str,
    mgr: 'WorkspaceManager',
    *,
    workspace_name: str = "",
) -> tuple[str, Path]:
    """Resolve a workspace ref to a registered workspace name.

    ``workspace_ref`` may already be a registered workspace name, or it may
    be a filesystem path to a project root / ``.aide`` directory.
    """
    ref = str(workspace_ref).strip()
    if not ref:
        raise ValueError("workspace is required")

    existing = mgr.get_workspace(ref)
    if existing is not None:
        return existing.name, Path(existing.project_root).expanduser().resolve()

    candidate_path = Path(ref).expanduser()
    looks_like_path = (
        candidate_path.is_absolute()
        or any(sep in ref for sep in ("/", "\\"))
        or ref.endswith(_WS_DIR_NAME)
    )
    if candidate_path.exists():
        derived_name, project_root = _derive_workspace_name(candidate_path, mgr)
        name = workspace_name.strip() or derived_name
        if workspace_name.strip() and mgr.get_workspace(name) is not None:
            mgr.set_runtime_project_root(name, project_root)
            return name, project_root
        mgr.create_workspace(name, project_root=str(project_root))
        return name, project_root

    if looks_like_path:
        raise ValueError(f"Workspace path does not exist: {candidate_path.resolve()}")
    raise ValueError(f"Workspace '{ref}' not found")


def bootstrap_workspace(
    workspace_path: str,
    model: str | None = None,
    *,
    executor: 'Executor | None' = None,
    executor_name: str | None = None,
    workspace_name: str = "",
) -> WorkspaceContext:
    """Turn a filesystem path into a fully-initialised workspace context.

    This is the single-workspace equivalent of what ``_gateway_loop``
    builds for multi-workspace mode.  Both ``_chat_loop`` and
    ``connector_run`` use this to get a consistent setup.
    """
    pctx = init_platform(model, executor=executor, executor_name=executor_name)

    workspace_name, _ = ensure_workspace_registered(
        workspace_path,
        pctx.workspace_manager,
        workspace_name=workspace_name,
    )

    # Resolve config_root and data_root from the registered record
    config_root: Path | None = None
    try:
        cr = pctx.workspace_manager.resolve_config_root(workspace_name)
        if cr.is_dir():
            config_root = cr
    except (ValueError, OSError):
        pass

    data_root = pctx.workspace_manager.resolve_data_root(workspace_name)

    pctx.gateway.set_default_workspace(workspace_name)

    return WorkspaceContext(
        config=pctx.config,
        workspace_manager=pctx.workspace_manager,
        gateway=pctx.gateway,
        executor=pctx.executor,
        event_bus=pctx.event_bus,
        cron_scheduler=pctx.cron_scheduler,
        workspace_name=workspace_name,
        config_root=config_root,
        data_root=data_root,
    )


def configure_live_runtime_services(
    pctx: PlatformContext | WorkspaceContext,
    *,
    include_global_channels: bool = True,
    title: str = "intent-claw gateway",
    enable_worker_registry: bool = True,
) -> LiveRuntimeServices:
    """Create the HTTP-facing managers/app for a platform context."""
    from intent_claw.connector.manager import ConnectorManager
    from intent_claw.gateway.app import create_app
    from intent_claw.hooks import load_hooks
    from intent_claw.ingress.channel_manager import ChannelManager
    from intent_claw.ingress.store import ChannelStore

    channel_store = ChannelStore()
    channel_manager = ChannelManager(pctx.event_bus, pctx.gateway)
    connector_manager = ConnectorManager(
        resource_root=pctx.workspace_manager.resource_root,
        event_bus=pctx.event_bus,
        gateway=pctx.gateway,
        cron_scheduler=pctx.cron_scheduler,
        wm=pctx.workspace_manager,
        hooks=load_hooks(pctx.workspace_manager.resource_root),
    )
    pctx.workspace_manager.set_channel_manager(channel_manager)
    pctx.workspace_manager.set_connector_manager(connector_manager)
    pctx.cron_scheduler.set_connector_manager(connector_manager)

    fastapi_app = create_app(
        workspace_manager=pctx.workspace_manager,
        event_bus=pctx.event_bus,
        cron_scheduler=pctx.cron_scheduler,
        channel_manager=channel_manager,
        gateway=pctx.gateway,
        channel_store=channel_store,
        connector_manager=connector_manager,
        enable_worker_registry=enable_worker_registry,
    )
    fastapi_app.title = title

    if include_global_channels:
        # Global channels are materialized lazily from workspace state when workspaces start.
        # No eager registration is required here.
        pass

    return LiveRuntimeServices(
        channel_manager=channel_manager,
        connector_manager=connector_manager,
        fastapi_app=fastapi_app,
        channel_store=channel_store,
    )


class SingleWorkspaceRuntime:
    """Small lifecycle wrapper for CLI commands that target one workspace."""

    def __init__(
        self,
        workspace_ref: str,
        model: str | None = None,
        *,
        executor: "Executor | None" = None,
        executor_name: str | None = None,
    ) -> None:
        self._workspace_ref = workspace_ref
        self._model = model
        self._executor = executor
        self._executor_name = executor_name
        self._ctx: WorkspaceContext | None = None
        self._live_title: str | None = None
        self._enable_worker_registry = True
        self._live_services: LiveRuntimeServices | None = None
        self._channel_task: asyncio.Task | None = None
        self.fastapi_app: "FastAPI | None" = None

    @classmethod
    def bootstrap(
        cls,
        workspace_ref: str,
        model: str | None = None,
        *,
        executor: "Executor | None" = None,
        executor_name: str | None = None,
    ) -> "SingleWorkspaceRuntime":
        return cls(workspace_ref, model, executor=executor, executor_name=executor_name)

    def configure_live_services(
        self,
        *,
        title: str = "intent-claw workspace runtime",
        enable_worker_registry: bool = True,
    ) -> None:
        self._live_title = title
        self._enable_worker_registry = enable_worker_registry

    async def start(
        self,
        *,
        host: str = "",
        port: int | None = None,
        live_services: bool = False,
        workspace_name: str = "",
    ) -> WorkspaceContext:
        if self._ctx is None:
            self._ctx = bootstrap_workspace(
                self._workspace_ref,
                self._model,
                executor=self._executor,
                executor_name=self._executor_name,
                workspace_name=workspace_name,
            )
            if workspace_name:
                _override_workspace_project_root(
                    self._ctx.workspace_manager,
                    self._ctx.workspace_name,
                    Path(self._workspace_ref).expanduser().resolve(),
                )

        if host or port is not None:
            self._ctx.workspace_manager.set_runtime_mode(
                "workspace-runtime",
                host=host,
                port=port,
            )

        if self._ctx.executor is not None:
            await self._ctx.executor.connect()

        await self._ctx.cron_scheduler.start()
        if not workspace_name:
            await self._ctx.workspace_manager.start()
        await self._ctx.workspace_manager.ensure_started(self._ctx.workspace_name)

        if live_services or self._live_title:
            self._live_services = configure_live_runtime_services(
                self._ctx,
                include_global_channels=True,
                title=self._live_title or "intent-claw workspace runtime",
                enable_worker_registry=self._enable_worker_registry,
            )
            self.fastapi_app = self._live_services.fastapi_app
            await self._live_services.connector_manager.start()
            if self._channel_task is None:
                self._channel_task = asyncio.create_task(
                    self._live_services.channel_manager.start_all(),
                    name=f"workspace-channels:{self._ctx.workspace_name}",
                )

        return self._ctx

    async def shutdown(self) -> None:
        if self._channel_task is not None:
            self._channel_task.cancel()
            try:
                await self._channel_task
            except asyncio.CancelledError:
                pass
            self._channel_task = None

        if self._live_services is not None:
            await self._live_services.channel_manager.stop_all()
            await self._live_services.connector_manager.stop()
            self._live_services = None
            self.fastapi_app = None

        if self._ctx is None:
            return

        await self._ctx.workspace_manager.stop()
        await self._ctx.cron_scheduler.stop()
        if self._ctx.executor is not None:
            await self._ctx.executor.disconnect()
        self._ctx = None


def _override_workspace_project_root(
    mgr: "WorkspaceManager",
    workspace_name: str,
    project_root: Path,
) -> None:
    """Point this process's workspace record at the mounted project path.

    Sandboxed workers share the host intent.db, whose workspace record stores
    the host project path.  Inside Docker that path is not meaningful; the
    mounted workspace is always ``/workspace``.  This adjustment is process-local
    in practice for sandbox workers and keeps task/resource lookups under the
    original workspace name.
    """
    mgr.set_runtime_project_root(workspace_name, project_root)
