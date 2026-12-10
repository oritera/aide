"""WorkspaceManager — thin facade over resource, channel, and lifecycle services."""

import hashlib
import json
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel

from intent_config.paths import AIDE_WORKSPACE_DIRNAME
from intent_claw.models.api import ResourceContentResponse
from intent_claw.models.ingress import ChannelBinding
from intent_claw.models.types import JsonObject
from intent_claw.models.workspace import (
    Catalog,
    ResourceBindingSet,
    ResourceType,
    WorkspaceCreate,
    WorkspaceInfo,
    WorkspaceRuntimeState,
    WorkspaceStatus,
    WorkspaceTemplateBody,
    WorkspaceTemplateDefinition,
    WorkspaceUpdate,
)
from intent_claw.paths import RESOURCES_DIR, RESOURCE_DIR_NAMES
from intent_claw.agent.resources import ensure_managed_prompt_assets
from intent_claw.workspace._lifecycle import WorkspaceInstance, WorkspaceLifecycle
from intent_claw.workspace.channels import WorkspaceChannelService
from intent_claw.workspace.layout import workspace_layout
from intent_claw.workspace.resource_service import ResourceService
from intent_claw.workspace.store import ResourceRecord, ResourceStore, WorkspaceRecord, WorkspaceStore

if TYPE_CHECKING:
    from intent_config import AideConfig
    from intent_core.executor.base import Executor
    from intent_core.runtime.event import EventBus
    from intent_claw.connector.manager import ConnectorManager
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ingress.channel_manager import ChannelManager
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.registry.manager import RegistryManager
    from intent_claw.session.index import SessionIndexStore
    from intent_claw.session.manager import SessionManager
    from intent_claw.task.worker import WorkerPool
else:
    from intent_config import AideConfig

log = logging.getLogger(__name__)

_WS_DIR_NAME = AIDE_WORKSPACE_DIRNAME


class WorkspaceManager:
    """Central workspace facade — delegates to ResourceService, WorkspaceChannelService, WorkspaceLifecycle."""

    def __init__(
        self,
        config: AideConfig,
        executor: "Executor | None" = None,
        event_bus: "EventBus | None" = None,
        cron_scheduler: "CronScheduler | None" = None,
        resource_root: Path | None = None,
        config_path: Path | None = None,
    ) -> None:
        self._config = config
        self._config_path = config_path
        self._executor = executor
        self._event_bus = event_bus
        self._cron = cron_scheduler
        self._store = WorkspaceStore()
        self._resource_store = ResourceStore()
        self._instances: dict[str, WorkspaceInstance] = {}
        self._builtin_resource_root = RESOURCES_DIR.resolve()
        self._user_resource_root = (Path(self._config.claw.data_root).expanduser() / "resources").resolve()
        requested_resource_root = self._user_resource_root if resource_root is None else Path(resource_root)
        self._resource_root = self._validate_mutable_resource_root(requested_resource_root)
        self._skill_registry: "RegistryManager | None" = None
        self._skill_registry_ready = False
        self._gateway: "ExecutionGateway | None" = None
        self._connector_manager: "ConnectorManager | None" = None
        self._channel_manager: "ChannelManager | None" = None
        self._runtime_state: WorkspaceRuntimeState | None = None
        self._runtime_project_roots: dict[str, Path] = {}
        self._worker_pools: dict[str, "WorkerPool"] = {}
        self._worker_pool_tasks: dict[str, object] = {}
        self._worker_processes: dict[str, object] = {}

        self._ensure_resource_dirs()
        ensure_managed_prompt_assets(self._resource_root)

        # ── Delegate services ──
        self._resources = ResourceService(
            resource_root=self._resource_root,
            builtin_resource_root=self._builtin_resource_root,
            resource_store=self._resource_store,
            workspace_store=self._store,
        )
        self._channels = WorkspaceChannelService(
            workspace_store=self._store,
            channel_manager=None,
            instances=self._instances,
        )
        self._lifecycle = WorkspaceLifecycle(self)

    # ── Properties ─────────────────────────────────────────────────────

    @property
    def resource_root(self) -> Path:
        return self._resource_root

    @property
    def config_path(self) -> Path | None:
        return self._config_path

    @property
    def config(self) -> AideConfig:
        return self._config

    @property
    def cron_scheduler(self) -> "CronScheduler | None":
        return self._cron

    @property
    def runtime_state(self) -> WorkspaceRuntimeState | None:
        return self._runtime_state

    @property
    def skill_registry(self) -> "RegistryManager | None":
        if not self._skill_registry_ready:
            self._skill_registry = self._init_skill_registry()
            self._skill_registry_ready = True
        return self._skill_registry

    @property
    def gateway_url(self) -> str:
        if self._runtime_state is None:
            return ""
        host = self._runtime_state.host or "127.0.0.1"
        port = self._runtime_state.port
        if not port:
            return ""
        scheme = "ws"
        return f"{scheme}://{host}:{port}"

    # ── Setters for external managers ──────────────────────────────────

    def set_gateway(self, gateway: "ExecutionGateway") -> None:
        self._gateway = gateway

    def set_connector_manager(self, cm: "ConnectorManager") -> None:
        self._connector_manager = cm

    def set_channel_manager(self, cm: "ChannelManager") -> None:
        self._channel_manager = cm
        self._channels.set_channel_manager(cm)

    def set_worker_pool(self, workspace: str, pool: "WorkerPool") -> None:
        self._worker_pools[workspace] = pool

    def get_worker_pool(self, workspace: str) -> "WorkerPool | None":
        return self._worker_pools.get(workspace)

    # ── Config update (delegates to lifecycle) ─────────────────────────

    async def update_config_async(self, config: AideConfig) -> None:
        await self._lifecycle.update_config_async(config)

    def update_config(self, config: AideConfig) -> None:
        self._lifecycle.update_config(config)

    # ── Path resolution ────────────────────────────────────────────────

    def _get_project_root(self, name: str) -> Path:
        record = self._store.get(name)
        if not record:
            raise ValueError(f"Workspace '{name}' not found or has no project_root")
        return self._get_project_root_from_record(record)

    def _get_project_root_from_record(self, record: WorkspaceRecord) -> Path:
        runtime_root = self._runtime_project_roots.get(record.name)
        if runtime_root is not None:
            return runtime_root
        if not record.project_root:
            raise ValueError(f"Workspace '{record.name}' has no project_root")
        return Path(record.project_root).expanduser().resolve()

    def set_runtime_project_root(self, workspace: str, project_root: Path) -> None:
        self._runtime_project_roots[workspace] = Path(project_root).expanduser().resolve()

    def resolve_config_root(self, name: str) -> Path:
        return self._get_project_root(name) / _WS_DIR_NAME

    def resolve_data_root(self, name: str) -> Path:
        return self.resolve_config_root(name)

    def resolve_project_root(self, name: str) -> Path:
        return self._get_project_root(name)

    def _config_root_from_record(self, record: WorkspaceRecord) -> Path:
        return self._get_project_root_from_record(record) / _WS_DIR_NAME

    def _resolve_data_root_from_record(self, record: WorkspaceRecord) -> Path:
        return self._config_root_from_record(record)

    # ── Session access ─────────────────────────────────────────────────

    def session_manager(self, name: str) -> "SessionManager":
        from intent_claw.session.manager import SessionManager
        return SessionManager(self.resolve_data_root(name))

    def session_index_store(self, name: str) -> "SessionIndexStore":
        from intent_claw.session.index import SessionIndexStore
        return SessionIndexStore(self.resolve_data_root(name))

    def load_session(self, name: str, session_id: str):
        return self.session_manager(name).load(session_id)

    def get_indexed_session(self, name: str, session_id: str):
        return self.session_index_store(name).get_session(session_id)

    def runtime_state_path(self, name: str) -> Path:
        return workspace_layout(self.resolve_data_root(name)).runtime_state_path

    # ── Runtime state ──────────────────────────────────────────────────

    def get_runtime_state(self, name: str) -> WorkspaceRuntimeState | None:
        if name in self._instances and self._runtime_state is not None:
            return self._runtime_state
        return self._lifecycle.load_runtime_state(name)

    def set_runtime_mode(
        self,
        mode: str = "gateway",
        *,
        host: str = "127.0.0.1",
        port: int = 0,
        workspace: str = "",
    ) -> None:
        import os
        self._runtime_state = WorkspaceRuntimeState(
            host=host,
            port=port,
            mode=mode,
            pid=os.getpid(),
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        if workspace:
            self._lifecycle._write_runtime_state(workspace)

    def clear_runtime_mode(self, workspace: str = "") -> None:
        self._runtime_state = None
        if workspace:
            self._lifecycle._clear_runtime_state(workspace)

    # ── Instance access ────────────────────────────────────────────────

    def get_instance(self, name: str) -> WorkspaceInstance | None:
        return self._instances.get(name)

    def is_workspace_running(self, name: str) -> bool:
        return name in self._instances

    # ── Resource CRUD (delegates to ResourceService) ───────────────────

    def list_global_skills(self) -> list[ResourceRecord]:
        return self._resources.list_resources(ResourceType.SKILL)

    def get_global_skill(self, name: str) -> ResourceContentResponse | None:
        return self._resources.get_resource(ResourceType.SKILL, name)

    def put_global_skill(
        self,
        name: str,
        content: str,
        *,
        description: str = "",
        always: bool = False,
        requirements: list[str] | None = None,
    ) -> None:
        metadata: JsonObject = {}
        if always:
            metadata["always"] = True
        if requirements:
            metadata["requirements"] = list(requirements)

        fm: JsonObject = {"name": name}
        if description:
            fm["description"] = description
        if always:
            fm["always"] = True
        if requirements:
            fm["requirements"] = list(requirements)
        fm_str = yaml.dump(fm, allow_unicode=True, default_flow_style=False).strip()
        full_content = f"---\n{fm_str}\n---\n{content}"

        self._resources.put_resource(
            ResourceType.SKILL, name, full_content,
            description=description, metadata=metadata,
        )

    def delete_global_skill(self, name: str) -> bool:
        return self._resources.delete_resource(ResourceType.SKILL, name)

    def list_global_patterns(self) -> list[ResourceRecord]:
        return self._resources.list_resources(ResourceType.PATTERN)

    def get_global_pattern(self, name: str) -> ResourceContentResponse | None:
        return self._resources.get_resource(ResourceType.PATTERN, name)

    def put_global_pattern(self, name: str, content: str, *, description: str = "") -> None:
        self._resources.put_resource(ResourceType.PATTERN, name, content, description=description)

    def delete_global_pattern(self, name: str) -> bool:
        return self._resources.delete_resource(ResourceType.PATTERN, name)

    def list_global_connectors(self) -> list[ResourceRecord]:
        return self._resources.list_resources(ResourceType.CONNECTOR)

    def get_global_connector(self, name: str) -> ResourceContentResponse | None:
        return self._resources.get_resource(ResourceType.CONNECTOR, name)

    def put_global_connector(self, name: str, content: str, *, description: str = "") -> None:
        self._resources.put_resource(ResourceType.CONNECTOR, name, content, description=description)

    def delete_global_connector(self, name: str) -> bool:
        return self._resources.delete_resource(ResourceType.CONNECTOR, name)

    def list_global_tasks(self) -> list[ResourceRecord]:
        return self._resources.list_resources(ResourceType.TASK)

    def get_global_task(self, name: str) -> ResourceContentResponse | None:
        return self._resources.get_resource(ResourceType.TASK, name)

    def put_global_task(self, name: str, content: str, *, description: str = "") -> None:
        self._resources.put_resource(ResourceType.TASK, name, content, description=description)

    def delete_global_task(self, name: str) -> bool:
        return self._resources.delete_resource(ResourceType.TASK, name)

    def list_global_prompts(self) -> list[ResourceRecord]:
        return self._resources.list_resources(ResourceType.PROMPT)

    def get_global_prompt(self, name: str) -> ResourceContentResponse | None:
        return self._resources.get_resource(ResourceType.PROMPT, name)

    def put_global_prompt(self, name: str, content: str, *, description: str = "") -> None:
        self._resources.put_resource(ResourceType.PROMPT, name, content, description=description)

    def delete_global_prompt(self, name: str) -> bool:
        return self._resources.delete_resource(ResourceType.PROMPT, name)

    def list_global_memories(self) -> list[ResourceRecord]:
        return self._resources.list_resources(ResourceType.MEMORY)

    def get_global_memory(self, name: str) -> ResourceContentResponse | None:
        return self._resources.get_resource(ResourceType.MEMORY, name)

    def put_global_memory(self, name: str, content: str, *, description: str = "") -> None:
        self._resources.put_resource(ResourceType.MEMORY, name, content, description=description)

    def delete_global_memory(self, name: str) -> bool:
        return self._resources.delete_resource(ResourceType.MEMORY, name)

    def add_workspace_toolset(self, workspace: str, namespace: str, toolset: str) -> dict[str, object]:
        from intent_claw.tool_manager import WorkspaceToolManager

        record = self._store.get(workspace)
        if record is None:
            raise ValueError(f"Workspace '{workspace}' not found")
        key = WorkspaceToolManager.format_toolset_key(namespace, toolset)
        parsed = WorkspaceToolManager.parse_toolset_key(key)
        if parsed is None or not WorkspaceToolManager.toolset_exists(*parsed):
            raise ValueError(f"Toolset '{key}' not found")

        config_root = self._config_root_from_record(record)
        config_root.mkdir(parents=True, exist_ok=True)
        tools_yaml = config_root / "tools.yaml"
        data: dict[str, object] = {}
        if tools_yaml.exists():
            raw = yaml.safe_load(tools_yaml.read_text(encoding="utf-8")) or {}
            if isinstance(raw, dict):
                data = dict(raw)
        current = [
            str(item).strip()
            for item in data.get("toolsets", [])
            if isinstance(item, str) and str(item).strip()
        ] if isinstance(data.get("toolsets"), list) else []
        added = key not in current
        if added:
            data["toolsets"] = [*current, key]
            tools_yaml.write_text(
                yaml.dump(data, default_flow_style=False, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        return {"added": added, "namespace": namespace, "toolset": toolset, "toolsets": data.get("toolsets", current)}

    def get_workspace_pattern(self, workspace_name: str, pattern_name: str) -> ResourceContentResponse | None:
        if self.get_workspace(workspace_name) is None:
            return None
        config_root = self.resolve_config_root(workspace_name)
        return self._resources.get_workspace_pattern(config_root, pattern_name)

    # ── Templates (delegates to ResourceService) ───────────────────────

    def list_global_templates(self) -> list[WorkspaceTemplateDefinition]:
        return self._resources.list_templates()

    def get_global_template(self, name: str) -> WorkspaceTemplateDefinition | None:
        return self._resources.get_template(name)

    def put_global_template(
        self,
        name: str,
        definition: WorkspaceTemplateBody | WorkspaceTemplateDefinition | JsonObject,
        *,
        force: bool = True,
    ) -> None:
        self._resources.put_template(name, definition, force=force)

    def delete_global_template(self, name: str) -> bool:
        return self._resources.delete_template(name)

    def _require_global_template(self, name: str) -> WorkspaceTemplateDefinition:
        return self._resources.require_template(name)

    # ── Catalog & infra ────────────────────────────────────────────────

    def get_catalog(self) -> Catalog:
        return self._resources.get_catalog()

    # ── Channel management (delegates to WorkspaceChannelService) ──────

    @staticmethod
    def _workspace_channel_logical_name(config: JsonObject) -> str:
        return WorkspaceChannelService.logical_name(config)

    @staticmethod
    def _workspace_channel_runtime_name(workspace: str, channel_name: str) -> str:
        return WorkspaceChannelService.runtime_name(workspace, channel_name)

    def list_workspace_channel_configs(self, workspace: str) -> list[JsonObject]:
        return self._channels.list_configs(workspace)

    def get_workspace_channel_config(self, workspace: str, channel_name: str) -> JsonObject | None:
        return self._channels.get_config(workspace, channel_name)

    def put_workspace_channel_config(self, workspace: str, channel_name: str, config: JsonObject) -> JsonObject:
        return self._channels.put_config(workspace, channel_name, config)

    def delete_workspace_channel_config(self, workspace: str, channel_name: str) -> bool:
        return self._channels.delete_config(workspace, channel_name)

    def is_workspace_channel_running(self, workspace: str, channel_name: str) -> bool:
        return self._channels.is_running(workspace, channel_name)

    async def apply_workspace_channel(self, workspace: str, channel_name: str) -> bool:
        return await self._channels.apply(workspace, channel_name)

    async def stop_workspace_channel_runtime(self, workspace: str, channel_name: str) -> bool:
        return await self._channels.stop(workspace, channel_name)

    async def restart_workspace_channel(self, workspace: str, channel_name: str) -> bool:
        return await self._channels.restart(workspace, channel_name)

    # ── Workspace lifecycle (delegates to WorkspaceLifecycle) ──────────

    async def start_workspace(self, name: str) -> WorkspaceStatus:
        return await self._lifecycle.start_workspace(name)

    async def stop_workspace(self, name: str) -> WorkspaceStatus:
        return await self._lifecycle.stop_workspace(name)

    async def ensure_started(self, name: str):
        """Ensure workspace is running and return its scheduler (worker mode only)."""
        return await self._lifecycle.ensure_started(name)

    async def start(self) -> None:
        await self._lifecycle.start_all()

    async def stop(self) -> None:
        await self._lifecycle.stop_all()

    def get_status(self, name: str) -> WorkspaceStatus:
        instance = self._instances.get(name)
        record = self._store.get(name)
        cron_job_ids: list[str] = []
        if self._cron is not None:
            cron_job_ids = [j.id for j in self._cron.list_jobs(workspace=name)]

        if instance is not None:
            main_task = instance.scheduler.main_task if instance.scheduler else None
            return WorkspaceStatus(
                name=name, enabled=True,
                loop_running=main_task is not None and not main_task.done(),
                cron_job_ids=cron_job_ids,
                event_subscriptions_active=bool(instance.event_handlers),
                runtime=self._runtime_state,
            )
        persisted_runtime = self._lifecycle.load_runtime_state(name)
        persisted_running = self._lifecycle.runtime_pid_is_alive(persisted_runtime)
        return WorkspaceStatus(
            name=name,
            enabled=record.enabled if record else False,
            loop_running=persisted_running,
            cron_job_ids=cron_job_ids,
            runtime=persisted_runtime if persisted_running else None,
        )

    def create_sub_agent_loop(self, ws_path: Path, *, config_root: Path | None = None, scheduler=None):
        return self._lifecycle.create_sub_agent_loop(ws_path, config_root=config_root, scheduler=scheduler)

    # ── Workspace CRUD ─────────────────────────────────────────────────

    def list_workspaces(self) -> list[WorkspaceInfo]:
        return [self._record_to_info(r) for r in self._store.list_all()]

    def get_workspace(self, name: str) -> WorkspaceInfo | None:
        record = self._store.get(name)
        return self._record_to_info(record) if record else None

    def create_workspace(self, name: str, **kwargs: object) -> WorkspaceInfo:
        payload = WorkspaceCreate(name=name, **kwargs)
        project_root = payload.project_root
        if not project_root:
            raise ValueError(
                "project_root is required — use 'aide workspace attach' or "
                "'aide workspace new' to create workspaces"
            )
        payload.project_root = self._validated_project_root_value(project_root, workspace_name=name)
        if payload.template:
            template = self._require_global_template(payload.template)
            if payload.sandbox is None:
                payload.sandbox = template.sandbox

        existing = self._store.get(name)
        if existing is not None:
            existing_pr = str(Path(existing.project_root).expanduser().resolve()) if existing.project_root else ""
            given_pr = str(Path(project_root).expanduser().resolve())
            if existing_pr == given_pr:
                if existing.template:
                    self._apply_template_sandbox_to_record(existing)
                    self._store.save(existing)
                if payload.sandbox is not None:
                    self._apply_sandbox_spec_to_record(existing, payload.sandbox)
                    self._store.save(existing)
                self._ensure_workspace_roots(existing)
                self._ensure_workspace_identity(existing)
                if payload.tasks or payload.prompts:
                    binding_set = self._load_binding_set(existing)
                    for field in ResourceType.legacy_selection_field_names():
                        vals = getattr(payload, field)
                        if vals:
                            resource_type = ResourceType.from_field_name(field)
                            if resource_type is not None:
                                binding_set.set_type(resource_type, vals)
                    self._save_binding_set(existing, binding_set)
                    self._store.save(existing)
                self.sync_workspace_resources(name)
                self._bootstrap_workspace_tasks(name, self._config_root_from_record(existing))
                return self._record_to_info(existing)
            raise ValueError(f"Workspace '{name}' already exists with different project_root")

        record = self._workspace_record_from_create(payload)
        self._ensure_workspace_roots(record)
        self._ensure_workspace_identity(record)
        self._store.save(record)
        self.sync_workspace_resources(name)
        self._bootstrap_workspace_tasks(name, self._config_root_from_record(record))
        return self._record_to_info(record)

    def update_workspace(self, name: str, **kwargs: object) -> WorkspaceInfo | None:
        record = self._store.get(name)
        if record is None:
            return None

        payload = WorkspaceUpdate(**kwargs)
        sync_required = any(
            getattr(payload, key) is not None
            for key in ("project_root", "template", *ResourceType.field_names())
        )

        if payload.description is not None:
            record.description = payload.description
        if payload.project_root is not None:
            record.project_root = self._validated_project_root_value(payload.project_root, workspace_name=name)
        if payload.template is not None:
            if payload.template:
                template = self._require_global_template(payload.template)
            record.template = payload.template
            if payload.template:
                record.sandbox_enabled = template.sandbox.enabled
                record.sandbox_image = template.sandbox.image
            else:
                record.sandbox_enabled = False
                record.sandbox_image = ""
        if payload.executor is not None:
            record.executor = payload.executor
        if payload.sandbox is not None:
            self._apply_sandbox_spec_to_record(record, payload.sandbox)
        resource_fields = ResourceType.field_names()
        if any(getattr(payload, f) is not None for f in resource_fields):
            binding_set = self._load_binding_set(record)
            for field in resource_fields:
                new_val = getattr(payload, field)
                if new_val is not None:
                    resource_type = ResourceType.from_field_name(field)
                    if resource_type is not None:
                        binding_set.set_type(resource_type, new_val)
            self._save_binding_set(record, binding_set)
        if payload.channels is not None:
            record.channels = json.dumps(payload.channels)
        if payload.bindings is not None:
            record.bindings = self._serialize_models(payload.bindings)
        if payload.enabled is not None:
            record.enabled = payload.enabled

        self._store.save(record)
        if sync_required:
            self._ensure_workspace_identity(record)
            self.sync_workspace_resources(name)
        return self._record_to_info(record)

    async def delete_workspace(self, name: str) -> bool:
        if name in self._instances:
            if self._gateway:
                self._gateway.unregister_bindings(name)
            self._clear_workspace_task_cron(name)
            await self._channels.stop_all_for_workspace(name)
            await self._lifecycle._stop_instance(name)
        else:
            self._lifecycle._clear_runtime_state(name)

        from intent_claw.workspace.binding_store import BindingStore
        BindingStore().delete_by_workspace(name)
        return self._store.delete(name)

    # ── Workspace binding ──────────────────────────────────────────────

    def find_workspace_by_binding(self, channel: str, session_id: str) -> WorkspaceInfo | None:
        if not channel or not session_id:
            return None
        from intent_claw.workspace.binding_store import BindingStore
        workspace = BindingStore().get_workspace(channel, session_id)
        if workspace:
            record = self._store.get(workspace)
            if record is not None:
                return self._record_to_info(record)
        for record in self._store.list_all():
            for binding in self._load_bindings(record):
                if binding.channel == channel and binding.session_id == session_id:
                    return self._record_to_info(record)
        return None

    def bind_workspace(self, workspace: str, channel: str, session_id: str) -> WorkspaceInfo:
        if not channel or not session_id:
            raise ValueError("channel and session_id are required for workspace binding")
        record = self._store.get(workspace)
        if record is None:
            raise ValueError(f"Workspace '{workspace}' not found")
        from intent_claw.workspace.binding_store import BindingStore
        BindingStore().save_binding(workspace, channel, session_id)
        if self._gateway:
            self._gateway.register_bindings(workspace, [ChannelBinding(channel=channel, session_id=session_id)])
        return self._record_to_info(record)

    def unbind_workspace(self, channel: str, session_id: str) -> list[str]:
        if not channel or not session_id:
            raise ValueError("channel and session_id are required for workspace unbinding")
        from intent_claw.workspace.binding_store import BindingStore
        binding_store = BindingStore()
        workspace = binding_store.get_workspace(channel, session_id)
        if workspace:
            binding_store.delete_binding(channel, session_id)
            if self._gateway:
                self._gateway.unregister_bindings(workspace)
                bindings = [
                    ChannelBinding(channel=rec.channel, session_id=rec.session_id)
                    for rec in binding_store.list_by_workspace(workspace)
                ]
                if bindings:
                    self._gateway.register_bindings(workspace, bindings)
            return [workspace]

        records = {record.name: record for record in self._store.list_all()}
        parsed_bindings = {name: self._load_bindings(record) for name, record in records.items()}
        changed: set[str] = set()
        removed_from: list[str] = []
        for name, bindings in parsed_bindings.items():
            filtered = [b for b in bindings if not (b.channel == channel and b.session_id == session_id)]
            if len(filtered) == len(bindings):
                continue
            parsed_bindings[name] = filtered
            removed_from.append(name)
            changed.add(name)
        if not changed:
            return []
        self._save_workspace_bindings(records, parsed_bindings, changed)
        self._refresh_gateway_bindings(changed)
        return removed_from

    def derive_workspace_name(self, path: str | Path, *, preferred_name: str = "") -> tuple[str, Path]:
        ws_path = Path(path).expanduser().resolve()
        project_root = self._normalize_workspace_project_root(ws_path)
        if preferred_name:
            return preferred_name, project_root
        candidate = project_root.name
        existing = self.get_workspace(candidate)
        if existing is not None:
            existing_pr = str(Path(existing.project_root).expanduser().resolve())
            if existing_pr != str(project_root):
                suffix = hashlib.sha256(str(project_root).encode()).hexdigest()[:8]
                candidate = f"{candidate}-{suffix}"
        return candidate, project_root

    def attach_workspace(self, path: str | Path, *, name: str = "", **kwargs: object) -> WorkspaceInfo:
        workspace_name, project_root = self.derive_workspace_name(path, preferred_name=name)
        if not project_root.exists():
            raise ValueError(f"Directory does not exist: {project_root}")
        payload = dict(kwargs)
        payload["project_root"] = str(project_root)
        return self.create_workspace(workspace_name, **payload)

    def create_managed_workspace(self, name: str, **kwargs: object) -> WorkspaceInfo:
        safe_name = self._validate_managed_workspace_name(name)
        workspace_root = self._managed_workspace_root()
        workspace_root.mkdir(parents=True, exist_ok=True)
        target = (workspace_root / safe_name).resolve()
        if target.exists() and not target.is_dir():
            raise ValueError(f"Workspace path exists and is not a directory: {target}")
        if target.exists():
            existing = self.get_workspace(safe_name)
            if existing is None:
                raise ValueError(f"Directory already exists: {target}")
            existing_root = str(Path(existing.project_root).expanduser().resolve())
            if existing_root != str(target):
                raise ValueError(f"Workspace '{safe_name}' already exists with different project_root")
        else:
            target.mkdir(parents=True)
            result = subprocess.run(
                ["git", "init"], cwd=str(target), capture_output=True, text=True, timeout=30,
            )
            if result.returncode != 0:
                raise ValueError(result.stderr.strip() or f"git init failed for '{target}'")
            subprocess.run(
                ["git", "commit", "--allow-empty", "-m", "initial"],
                cwd=str(target), capture_output=True, text=True, timeout=30,
            )
        payload = dict(kwargs)
        payload["project_root"] = str(target)
        return self.create_workspace(safe_name, **payload)

    # ── Resource sync ──────────────────────────────────────────────────

    def sync_workspace_resources(self, name: str) -> None:
        from intent_claw.workspace import sync as res

        record = self._store.get(name)
        if record is None:
            raise ValueError(f"Workspace '{name}' not found")

        config_root, data_root = self._ensure_workspace_roots(record)
        desired = self._desired_workspace_resources(record)
        synced_paths = res.sync_resources(
            config_root, desired, root=self._resource_root,
            builtin_root=self._builtin_resource_root,
        )
        previous_paths = res.load_synced_paths(config_root)
        if not previous_paths:
            previous_state = res.load_previous_state(config_root)
            previous_paths = set(previous_state.keys())
        res.remove_stale_resources(config_root, synced_paths, previous_paths)
        res.save_synced_paths(config_root, synced_paths)
        res.cleanup_transition_files(config_root)

        self._clear_workspace_task_cron(name)
        self._bootstrap_workspace_tasks(name, config_root)

        if self._connector_manager is not None:
            try:
                self._connector_manager.reload(workspace=name)
            except Exception:
                log.warning("Failed to reload connectors for workspace '%s'", name, exc_info=True)

    # ── Private helpers ────────────────────────────────────────────────

    def _ensure_resource_dirs(self) -> None:
        for sub in RESOURCE_DIR_NAMES:
            (self._resource_root / sub).mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _validate_mutable_resource_root(root: Path) -> Path:
        root = root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _init_skill_registry(self, *, include_default_clawhub: bool = False) -> "RegistryManager | None":
        from intent_claw.registry.manager import RegistryManager
        return RegistryManager.from_config(self._config, include_default_clawhub=include_default_clawhub)

    @staticmethod
    def _validated_project_root_value(project_root: str, *, workspace_name: str) -> str:
        raw = str(project_root or "").strip()
        if not raw:
            raise ValueError(f"Workspace '{workspace_name}' must have a non-empty project_root")
        path = Path(raw).expanduser().resolve()
        if not path.exists():
            raise ValueError(f"project_root does not exist: {path}")
        if not path.is_dir():
            raise ValueError(f"project_root is not a directory: {path}")
        return str(path)

    def _ensure_workspace_roots(self, record: WorkspaceRecord) -> tuple[Path, Path]:
        config_root = self._config_root_from_record(record)
        project_root = self._get_project_root_from_record(record)
        self._ensure_git_repo(project_root)
        config_root.mkdir(parents=True, exist_ok=True)
        for sub in ("skills", "patterns", "connectors", "tools", "prompts", "tasks"):
            (config_root / sub).mkdir(exist_ok=True)
        from intent_claw.workspace.layout import migrate_workspace_layout, ensure_workspace_layout
        migrate_workspace_layout(config_root)
        ensure_workspace_layout(config_root)
        return config_root, config_root

    def _ensure_workspace_identity(self, record: WorkspaceRecord) -> None:
        config_root = self._config_root_from_record(record)
        config_root.mkdir(parents=True, exist_ok=True)
        for sub in ("skills", "patterns", "connectors", "tools", "prompts", "tasks"):
            (config_root / sub).mkdir(exist_ok=True)
        agents_md = config_root / "AGENTS.md"
        had_agents = agents_md.exists()

        if record.template:
            self._require_global_template(record.template)
            self._apply_template(config_root, record.template, ws_name=record.name)
        elif not had_agents:
            from intent_claw.agent.resources import create_prompt_loader
            agents_md.write_text(
                create_prompt_loader().render("workspace_identity", workspace_name=record.name) + "\n",
                encoding="utf-8",
            )

        if not self._is_github_workspace(record):
            return
        from intent_claw.workspace import github
        gh = github.load_yaml()
        if not had_agents:
            agents_md.write_text(gh["agents_md"], encoding="utf-8")

    def _ensure_git_repo(self, project_root: Path) -> None:
        if (project_root / ".git").exists():
            return
        log.info("Initializing git repository at %s", project_root)
        result = subprocess.run(
            ["git", "init"], cwd=str(project_root), capture_output=True, text=True, timeout=30,
        )
        if result.returncode != 0:
            log.warning("git init failed for %s: %s", project_root, result.stderr.strip())
            return
        subprocess.run(
            ["git", "commit", "--allow-empty", "-m", "initial"],
            cwd=str(project_root), capture_output=True, text=True, timeout=30,
        )

    def _apply_template(self, config_root: Path, template_name: str, *, ws_name: str) -> None:
        agents_md = config_root / "AGENTS.md"
        if not agents_md.exists():
            from intent_claw.agent.resources import create_prompt_loader
            agents_md.write_text(
                create_prompt_loader().render(
                    "workspace_identity", workspace_name=ws_name, template_name=template_name,
                ) + "\n",
                encoding="utf-8",
            )
        tools_yaml = config_root / "tools.yaml"
        if not tools_yaml.exists():
            try:
                template_path = self._resources._template_path(template_name)
                if not template_path.exists():
                    template_path = self._builtin_resource_root / "templates" / f"{template_name}.yaml"
                if template_path.exists():
                    raw = yaml.safe_load(template_path.read_text(encoding="utf-8")) or {}
                    toolsets = raw.get("toolsets")
                    if toolsets and isinstance(toolsets, list):
                        tools_yaml.write_text(
                            yaml.dump({"toolsets": toolsets}, default_flow_style=False, allow_unicode=True),
                            encoding="utf-8",
                        )
            except Exception:
                pass

    def _is_github_workspace(self, record: WorkspaceRecord) -> bool:
        from intent_claw.workspace import github
        return bool(self._config.claw.github and github.detect(self._get_project_root_from_record(record)))

    def _ensure_github_resource(self) -> None:
        from intent_claw.workspace import github
        gh = github.load_yaml()
        record = self._resource_store.get("connector:github_connector")
        connector_path = self._resource_root / "connectors" / "github_connector.py"
        current_content = connector_path.read_text("utf-8") if connector_path.exists() else ""
        if record is not None and record.description == gh["description"] and current_content == gh["connector"]:
            return
        self.put_global_connector("github_connector", gh["connector"], description=gh["description"])

    def _load_binding_set(self, record: WorkspaceRecord) -> ResourceBindingSet:
        raw = getattr(record, "resources_json", "{}")
        if raw and raw != "{}":
            try:
                return ResourceBindingSet.model_validate_json(raw)
            except Exception:
                log.warning("Failed to parse resources_json for workspace '%s'", record.name)
        ws_sel = self._load_workspace_resource_selection(record)
        return ResourceBindingSet.from_dict(ws_sel)

    def _save_binding_set(self, record: WorkspaceRecord, binding_set: ResourceBindingSet) -> None:
        record.resources_json = binding_set.model_dump_json()

    def _desired_workspace_resources(self, record: WorkspaceRecord) -> dict[str, list[str]]:
        binding_set = self._load_binding_set(record)
        desired = binding_set.as_dict()
        template_resources = self._template_resource_names(record.template)
        for kind in desired:
            for item in template_resources[kind]:
                if item not in desired[kind]:
                    desired[kind].append(item)
        if self._is_github_workspace(record):
            self._ensure_github_resource()
            if "github_connector" not in desired["connectors"]:
                desired["connectors"].append("github_connector")
        return desired

    def _template_resource_names(self, template_name: str) -> dict[str, list[str]]:
        resources = {field_name: [] for field_name in ResourceType.field_names()}
        if not template_name:
            return resources
        template = self._require_global_template(template_name)
        for resource_key in resources:
            resources[resource_key] = list(getattr(template.resources, resource_key))
        return resources

    def _apply_template_sandbox_to_record(self, record: WorkspaceRecord) -> None:
        from intent_claw.models.workspace import WorkspaceSandboxSpec
        if not record.template:
            return
        spec = self._require_global_template(record.template).sandbox
        record.sandbox_enabled = spec.enabled
        record.sandbox_image = spec.image

    @staticmethod
    def _apply_sandbox_spec_to_record(record: WorkspaceRecord, spec) -> None:
        if spec is None:
            return
        record.sandbox_enabled = spec.enabled
        record.sandbox_image = spec.image

    def _clear_workspace_task_cron(self, name: str) -> None:
        if self._cron is None:
            return
        for job_info in self._cron.list_jobs(workspace=name):
            if job_info.trigger_type == "task":
                self._cron.remove_job(job_info.id)

    def _bootstrap_workspace_tasks(self, name: str, config_root: Path) -> None:
        from intent_claw.task.manager import TaskManager
        manager = TaskManager(
            self._gateway, workspace_name=name,
            config_root=config_root, cron_scheduler=self._cron,
        )
        manager._sync_task_index(prune_missing=False)
        manager.ensure_default_task()
        for task in manager.list_tasks():
            if task.cron_expr and task.enabled:
                manager._refresh_cron(task)

    def _managed_workspace_root(self) -> Path:
        configured = self._config.claw.workspace
        if not configured.strip():
            raise ValueError("claw.workspace is not configured")
        return Path(configured).expanduser().resolve()

    @staticmethod
    def _validate_managed_workspace_name(name: str) -> str:
        candidate = name.strip()
        if not candidate:
            raise ValueError("workspace name is required")
        if candidate in {".", ".."}:
            raise ValueError(f"Invalid workspace name: {name}")
        if any(sep in candidate for sep in ("/", "\\")):
            raise ValueError(f"Workspace name must not contain path separators: {name}")
        return candidate

    @staticmethod
    def _normalize_workspace_project_root(path: Path) -> Path:
        if path.name == _WS_DIR_NAME:
            return path.parent.resolve()
        if (path / _WS_DIR_NAME).is_dir():
            return path.resolve()
        return path.resolve()

    def _save_workspace_bindings(self, records, parsed_bindings, changed) -> None:
        from intent_claw.workspace import binding
        binding.save(self._store, records, parsed_bindings, changed, self._serialize_models)

    def _refresh_gateway_bindings(self, workspaces: set[str]) -> None:
        from intent_claw.workspace import binding
        binding.refresh_gateway(self._gateway, self._store, workspaces, self._load_bindings)

    def _load_workspace_resource_selection(self, record: WorkspaceRecord) -> dict[str, list[str]]:
        config_root = self._config_root_from_record(record)
        sel_path = config_root / ".resource-selection.json"
        if not sel_path.exists():
            return {}
        try:
            raw = json.loads(sel_path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _serialize_models(items: list[BaseModel]) -> str:
        from intent_claw.lib.codec import dump_models
        return dump_models(items)

    @classmethod
    def _load_bindings(cls, record: WorkspaceRecord) -> list[ChannelBinding]:
        from intent_claw.lib.codec import load_objects
        return [ChannelBinding(**item) for item in load_objects(record.bindings)]

    @classmethod
    def _workspace_record_from_create(cls, payload: WorkspaceCreate) -> WorkspaceRecord:
        binding_set = ResourceBindingSet.from_dict(payload.resource_dict())
        return WorkspaceRecord(
            name=payload.name,
            description=payload.description,
            resources_json=binding_set.model_dump_json(),
            channels=json.dumps(payload.channels),
            bindings=cls._serialize_models(payload.bindings),
            project_root=payload.project_root,
            template=payload.template,
            executor=payload.executor,
            sandbox_enabled=payload.sandbox.enabled if payload.sandbox is not None else False,
            sandbox_image=payload.sandbox.image if payload.sandbox is not None else "",
        )

    def _record_to_info(self, record: WorkspaceRecord) -> WorkspaceInfo:
        from intent_claw.models.workspace import WorkspaceSandboxSpec
        from intent_claw.lib.codec import load_objects

        binding_set = self._load_binding_set(record)
        resources = binding_set.as_dict()
        return WorkspaceInfo(
            name=record.name,
            description=record.description,
            project_root=record.project_root,
            template=record.template,
            executor=record.executor,
            sandbox=WorkspaceSandboxSpec(enabled=record.sandbox_enabled, image=record.sandbox_image),
            patterns=resources["patterns"],
            skills=resources["skills"],
            connectors=resources["connectors"],
            tasks=resources["tasks"],
            prompts=resources["prompts"],
            memories=resources["memories"],
            channels=load_objects(record.channels),
            bindings=self._load_bindings(record),
            enabled=record.enabled,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )
