"""Task manager — CRUD, execution dispatch, cron registration."""

from __future__ import annotations

import logging
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

import yaml
from pydantic import BaseModel, ConfigDict, Field

from intent_claw.lib.markdown import parse_frontmatter
from intent_claw.models.execution import (
    ExecutionRequest,
    ExecutorSpec,
    PatternExecutionSpec,
    strip_execution_metadata,
)
from intent_claw.models.ioa_context import IOARequestContext
from intent_claw.models.task import TaskCreate, TaskRecord, TaskUpdate
from intent_claw.session.identity import DEFAULT_TASK_NAME
from intent_claw.task.loader import TASK_FILENAME, TaskLoader, parse_task_file
from intent_claw.task.resource_refs import (
    DEFAULT_EVALUATE_MODE,
    EvaluateMode,
    canonicalize_task_evaluate_config,
)
from intent_claw.task.store import TaskStore

if TYPE_CHECKING:
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ingress.gateway import ExecutionGateway

log = logging.getLogger(__name__)

_DEFAULT_TASK_DESCRIPTION = "Default task for ordinary workspace interactions."
_PRIOR_DEFAULT_TASK_DESCRIPTION = "Default fallback task for unmatched requests."


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _render_default_task_prompt(
    *,
    config_root: Path | None = None,
    workspace_name: str = "",
) -> str:
    from intent_claw.agent.resources import create_prompt_loader

    loader = create_prompt_loader(config_root=config_root)
    return loader.render(
        "task_default",
        workspace_name=workspace_name,
        task_name=DEFAULT_TASK_NAME,
    )


def _backfill_default_task_content(
    record: TaskRecord,
    *,
    config_root: Path | None = None,
    workspace_name: str = "",
) -> bool:
    changed = False
    if record.description == _PRIOR_DEFAULT_TASK_DESCRIPTION:
        record.description = _DEFAULT_TASK_DESCRIPTION
        changed = True
    if not record.task_md.strip():
        record.task_md = _render_default_task_prompt(
            config_root=config_root,
            workspace_name=workspace_name,
        )
        if not record.description:
            record.description = _DEFAULT_TASK_DESCRIPTION
        changed = True
    return changed


class TaskReindexStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scanned: int = 0
    created: int = 0
    updated: int = 0
    skipped: int = 0
    deleted: int = 0
    errors: int = 0

    def to_dict(self) -> dict[str, int]:
        return self.model_dump()


class TaskIndexProjection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str = ""
    task_dir: str = ""
    task_md: str = ""
    session_mode: str = "new"
    session_id_override: str = ""
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)
    pattern: str = "ralphloop"
    max_steps: int = 0
    context_mode: str = "continuous"
    node_context: dict[str, list[str]] = Field(default_factory=dict)
    tools: list[str] = Field(default_factory=list)
    default_evaluate_mode: EvaluateMode = DEFAULT_EVALUATE_MODE
    default_evaluate_resources: list[str] = Field(default_factory=list)
    node_evaluate_modes: dict[str, EvaluateMode] = Field(default_factory=dict)
    node_evaluate_resources: dict[str, list[str]] = Field(default_factory=dict)
    publish_outbound: bool = True
    cron_expr: str = ""
    enabled: bool = True


def _canonical_task_dir_key(task_dir: str) -> str:
    if not task_dir:
        return ""
    return os.path.normcase(str(Path(task_dir).resolve()))


def _task_index_projection_from_data(
    data: TaskCreate,
    *,
    task_dir: str,
) -> TaskIndexProjection:
    evaluate_config = canonicalize_task_evaluate_config(
        default_evaluate_mode=data.default_evaluate_mode,
        default_evaluate_resources=data.default_evaluate_resources,
        node_evaluate_modes=data.node_evaluate_modes,
        node_evaluate_resources=data.node_evaluate_resources,
    )
    return TaskIndexProjection(
        name=data.name,
        description=data.description,
        task_dir=task_dir,
        task_md=data.task_md,
        session_mode=data.session_mode,
        session_id_override=data.session_id_override,
        executor=data.executor,
        pattern=data.pattern,
        max_steps=data.max_steps,
        context_mode=data.context_mode,
        node_context=data.node_context,
        tools=list(data.tools),
        default_evaluate_mode=evaluate_config.default_evaluate_mode,
        default_evaluate_resources=evaluate_config.default_evaluate_resources,
        node_evaluate_modes=evaluate_config.node_evaluate_modes,
        node_evaluate_resources=evaluate_config.node_evaluate_resources,
        publish_outbound=data.publish_outbound,
        cron_expr=data.cron_expr,
        enabled=data.enabled,
    )


def _task_index_projection_from_record(record: TaskRecord) -> TaskIndexProjection:
    return TaskIndexProjection(
        name=record.name,
        description=record.description,
        task_dir=record.task_dir,
        task_md=record.task_md,
        session_mode=record.session_mode,
        session_id_override=record.session_id_override,
        executor=ExecutorSpec.from_storage(record.executor),
        pattern=record.pattern,
        max_steps=record.max_steps,
        context_mode=record.context_mode,
        node_context=record.node_context,
        tools=list(record.tools),
        default_evaluate_mode=record.default_evaluate_mode,
        default_evaluate_resources=record.default_evaluate_resources,
        node_evaluate_modes=record.node_evaluate_modes,
        node_evaluate_resources=record.node_evaluate_resources,
        publish_outbound=record.publish_outbound,
        cron_expr=record.cron_expr,
        enabled=record.enabled,
    )


def _render_task_markdown(
    *,
    name: str,
    description: str = "",
    task_md: str = "",
    session_mode: str = "new",
    session_id_override: str = "",
    executor: ExecutorSpec | None = None,
    pattern: str = "ralphloop",
    max_steps: int = 0,
    context_mode: str = "continuous",
    node_context: dict[str, list[str]] | None = None,
    tools: list[str] | None = None,
    default_evaluate_mode: EvaluateMode = DEFAULT_EVALUATE_MODE,
    default_evaluate_resources: list[str] | None = None,
    node_evaluate_modes: dict[str, EvaluateMode] | None = None,
    node_evaluate_resources: dict[str, list[str]] | None = None,
    publish_outbound: bool = True,
    cron_expr: str = "",
    enabled: bool = True,
    ioa: dict[str, object] | None = None,
) -> str:
    meta: dict[str, object] = {
        "name": name,
        "description": description,
    }
    if ioa:
        meta["ioa"] = dict(ioa)
    if session_mode != "new":
        meta["session_mode"] = session_mode
    if session_id_override:
        meta["session_id_override"] = session_id_override
    resolved_executor = executor if executor is not None else ExecutorSpec.inherit()
    executor_frontmatter = resolved_executor.frontmatter_value()
    if executor_frontmatter is not None:
        meta["executor"] = executor_frontmatter
    if pattern != "ralphloop":
        meta["pattern"] = pattern
    if max_steps > 0:
        meta["max_steps"] = max_steps
    if context_mode != "continuous":
        meta["context_mode"] = context_mode
    if node_context:
        meta["node_context"] = node_context
    if tools:
        meta["tools"] = list(tools)
    if default_evaluate_mode != DEFAULT_EVALUATE_MODE:
        meta["default_evaluate_mode"] = default_evaluate_mode
    if default_evaluate_mode == "autoapprove" and default_evaluate_resources:
        meta["default_evaluate_resources"] = default_evaluate_resources
    if node_evaluate_modes:
        meta["node_evaluate_modes"] = node_evaluate_modes
    if node_evaluate_resources:
        meta["node_evaluate_resources"] = node_evaluate_resources
    if publish_outbound is not True:
        meta["publish_outbound"] = publish_outbound
    if cron_expr:
        meta["cron_expr"] = cron_expr
    if enabled is not True:
        meta["enabled"] = enabled

    frontmatter = yaml.safe_dump(
        meta,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    ).strip()
    body = task_md.strip()
    return f"---\n{frontmatter}\n---\n\n{body}\n"


def _write_task_file(path: Path, task: TaskRecord) -> None:
    preserved_ioa: dict[str, object] | None = None
    if path.exists():
        raw_meta = parse_frontmatter(path.read_text(encoding="utf-8"))
        if isinstance(raw_meta, dict) and isinstance(raw_meta.get("ioa"), dict):
            preserved_ioa = dict(raw_meta["ioa"])
    path.write_text(
        _render_task_markdown(
            name=task.name,
            description=task.description,
            task_md=task.task_md,
            session_mode=task.session_mode,
            session_id_override=task.session_id_override,
            executor=ExecutorSpec.from_storage(task.executor),
            pattern=task.pattern,
            max_steps=task.max_steps,
            context_mode=task.context_mode,
            node_context=task.node_context,
            tools=task.tools,
            default_evaluate_mode=task.default_evaluate_mode,
            default_evaluate_resources=task.default_evaluate_resources,
            node_evaluate_modes=task.node_evaluate_modes,
            node_evaluate_resources=task.node_evaluate_resources,
            publish_outbound=task.publish_outbound,
            cron_expr=task.cron_expr,
            enabled=task.enabled,
            ioa=preserved_ioa,
        ),
        encoding="utf-8",
    )


def _task_file_path(task_dir: str) -> Path | None:
    if not task_dir:
        return None
    return Path(task_dir) / TASK_FILENAME


def _apply_task_create_fields(record: TaskRecord, data: TaskCreate) -> None:
    record.name = data.name
    record.description = data.description
    record.task_md = data.task_md
    record.session_mode = data.session_mode
    record.session_id_override = data.session_id_override
    record.executor = data.executor.storage_value()
    record.pattern = data.pattern
    record.max_steps = data.max_steps
    record.context_mode = data.context_mode
    record.node_context = data.node_context
    record.tools = list(data.tools)
    record.publish_outbound = data.publish_outbound
    record.cron_expr = data.cron_expr
    record.enabled = data.enabled
    evaluate_config = canonicalize_task_evaluate_config(
        default_evaluate_mode=data.default_evaluate_mode,
        default_evaluate_resources=data.default_evaluate_resources,
        node_evaluate_modes=data.node_evaluate_modes,
        node_evaluate_resources=data.node_evaluate_resources,
    )
    record.default_evaluate_mode = evaluate_config.default_evaluate_mode
    record.default_evaluate_resources = evaluate_config.default_evaluate_resources
    record.node_evaluate_modes = evaluate_config.node_evaluate_modes
    record.node_evaluate_resources = evaluate_config.node_evaluate_resources


def _record_from_task_create(
    task_id: str,
    workspace: str,
    task_dir: str,
    created_at: str,
    data: TaskCreate,
) -> TaskRecord:
    evaluate_config = canonicalize_task_evaluate_config(
        default_evaluate_mode=data.default_evaluate_mode,
        default_evaluate_resources=data.default_evaluate_resources,
        node_evaluate_modes=data.node_evaluate_modes,
        node_evaluate_resources=data.node_evaluate_resources,
    )
    return TaskRecord(
        id=task_id,
        name=data.name,
        workspace=workspace,
        description=data.description,
        task_dir=task_dir,
        task_md=data.task_md,
        session_mode=data.session_mode,
        session_id_override=data.session_id_override,
        executor=data.executor.storage_value(),
        pattern=data.pattern,
        max_steps=data.max_steps,
        context_mode=data.context_mode,
        node_context=data.node_context,
        tools=list(data.tools),
        default_evaluate_mode=evaluate_config.default_evaluate_mode,
        default_evaluate_resources=evaluate_config.default_evaluate_resources,
        node_evaluate_modes=evaluate_config.node_evaluate_modes,
        node_evaluate_resources=evaluate_config.node_evaluate_resources,
        publish_outbound=data.publish_outbound,
        cron_expr=data.cron_expr,
        enabled=data.enabled,
        created_at=created_at,
        updated_at=created_at,
    )


def _apply_task_evaluate_updates(record: TaskRecord, data: TaskUpdate) -> None:
    evaluate_config = canonicalize_task_evaluate_config(
        default_evaluate_mode=(
            data.default_evaluate_mode
            if data.default_evaluate_mode is not None
            else record.default_evaluate_mode
        ),
        default_evaluate_resources=(
            data.default_evaluate_resources
            if data.default_evaluate_resources is not None
            else record.default_evaluate_resources
        ),
        node_evaluate_modes=(
            data.node_evaluate_modes
            if data.node_evaluate_modes is not None
            else record.node_evaluate_modes
        ),
        node_evaluate_resources=(
            data.node_evaluate_resources
            if data.node_evaluate_resources is not None
            else record.node_evaluate_resources
        ),
    )
    record.default_evaluate_mode = evaluate_config.default_evaluate_mode
    record.default_evaluate_resources = evaluate_config.default_evaluate_resources
    record.node_evaluate_modes = evaluate_config.node_evaluate_modes
    record.node_evaluate_resources = evaluate_config.node_evaluate_resources


def _apply_task_update_fields(record: TaskRecord, data: TaskUpdate) -> None:
    payload = data.model_dump(exclude_none=True)
    payload.pop("default_evaluate_mode", None)
    payload.pop("default_evaluate_resources", None)
    payload.pop("node_evaluate_modes", None)
    payload.pop("node_evaluate_resources", None)
    payload.pop("executor", None)
    for key, value in payload.items():
        setattr(record, key, value)
    if data.executor is not None:
        record.executor = data.executor.storage_value()
    _apply_task_evaluate_updates(record, data)


def _sync_record_from_task_data(
    record: TaskRecord,
    data: TaskCreate,
    *,
    task_dir: str,
) -> bool:
    before = _task_index_projection_from_record(record)
    after = _task_index_projection_from_data(data, task_dir=task_dir)
    if before == after:
        return False

    _apply_task_create_fields(record, data)
    record.task_dir = task_dir
    return True


class TaskManager:
    """Central task management: CRUD + execution + cron lifecycle."""

    def __init__(
        self,
        gateway: "ExecutionGateway | None",
        workspace_name: str = "",
        config_root: Path | None = None,
        data_root: Path | None = None,
        cron_scheduler: "CronScheduler | None" = None,
    ) -> None:
        self._gateway = gateway
        self._workspace = workspace_name
        self._store = TaskStore()
        self._loader = TaskLoader(config_root) if config_root else None
        self._data_root = data_root
        self._cron = cron_scheduler

    def _tasks_root(self) -> Path | None:
        return self._loader._tasks_dir if self._loader is not None else None

    def _config_root(self) -> Path | None:
        tasks_root = self._tasks_root()
        return tasks_root.parent if tasks_root is not None else None

    def _resolve_task_dir(self, name: str) -> str:
        tasks_root = self._tasks_root()
        if tasks_root is None:
            return ""
        task_dir = tasks_root / name
        task_dir.mkdir(parents=True, exist_ok=True)
        return str(task_dir)

    def _ensure_record_task_dir(self, record: TaskRecord) -> None:
        if record.task_dir:
            Path(record.task_dir).mkdir(parents=True, exist_ok=True)
            return
        record.task_dir = self._resolve_task_dir(record.name)

    def _load_record_from_file(self, record: TaskRecord) -> None:
        task_file = _task_file_path(record.task_dir)
        if task_file is None or not task_file.exists():
            return
        data = parse_task_file(task_file)
        _apply_task_create_fields(record, data)

    def _sync_record_to_file(self, record: TaskRecord) -> None:
        self._ensure_record_task_dir(record)
        task_file = _task_file_path(record.task_dir)
        if task_file is None:
            return
        _write_task_file(task_file, record)
        canonical = parse_task_file(task_file)
        _apply_task_create_fields(record, canonical)

    def _move_task_dir_if_needed(self, record: TaskRecord, previous_name: str) -> None:
        if not record.task_dir or record.name == previous_name:
            return
        current_dir = Path(record.task_dir)
        tasks_root = self._tasks_root()
        if tasks_root is None:
            return
        try:
            current_dir.resolve().relative_to(tasks_root.resolve())
        except ValueError:
            return
        target_dir = tasks_root / record.name
        if current_dir.resolve() == target_dir.resolve():
            record.task_dir = str(target_dir)
            return
        if target_dir.exists():
            raise ValueError(f"Task directory already exists for {record.name!r}")
        current_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(current_dir), str(target_dir))
        record.task_dir = str(target_dir)

    def _delete_task_dir(self, task_dir: str) -> None:
        if not task_dir:
            return
        target = Path(task_dir)
        if not target.exists():
            return
        tasks_root = self._tasks_root()
        if tasks_root is None:
            return
        try:
            target.resolve().relative_to(tasks_root.resolve())
        except ValueError:
            log.warning("Refusing to delete task dir outside tasks root: %s", target)
            return
        shutil.rmtree(target)

    # ── Cron helpers ─────────────────────────────────────────────────

    def _cron_job_id(self, task_id: str) -> str:
        return f"task-cron:{task_id}"

    def _register_cron(self, task: TaskRecord) -> None:
        if not self._cron or not task.cron_expr or not task.enabled:
            return
        self._cron.add_job(
            task.cron_expr,
            task.id,  # prompt arg carries task_id for trigger_type="task"
            name=task.name,
            trigger_type="task",
            workspace=self._workspace,
            job_id=self._cron_job_id(task.id),
        )

    def _unregister_cron(self, task_id: str) -> None:
        if not self._cron:
            return
        self._cron.remove_job(self._cron_job_id(task_id))

    def _refresh_cron(self, task: TaskRecord) -> None:
        self._unregister_cron(task.id)
        self._register_cron(task)

    # ── CRUD ──────────────────────────────────────────────────────────

    def create(self, data: TaskCreate) -> TaskRecord:
        """Create a new task and persist to DB."""
        existing = self._store.get_by_name(self._workspace, data.name)
        if existing is not None:
            raise ValueError(
                f"Task with name {data.name!r} already exists in workspace {self._workspace!r}"
            )

        now = _now()
        task_id = uuid4().hex[:12]

        # Create task directory + TASK.md
        task_dir = ""
        if self._loader is not None:
            task_dir_path = self._loader._tasks_dir / data.name
            task_dir_path.mkdir(parents=True, exist_ok=True)
            task_dir = str(task_dir_path)
        record = _record_from_task_create(
            task_id=task_id,
            workspace=self._workspace,
            task_dir=task_dir,
            created_at=now,
            data=data,
        )
        if task_dir:
            _write_task_file(Path(task_dir) / TASK_FILENAME, record)

        self._store.save(record)
        self._register_cron(record)
        return record

    def get(self, task_id: str) -> TaskRecord | None:
        return self._store.get(task_id)

    def get_by_name(self, name: str) -> TaskRecord | None:
        return self._store.get_by_name(self._workspace, name)

    def list_tasks(self) -> list[TaskRecord]:
        return self._store.list_by_workspace(self._workspace)

    def update(self, task_id: str, data: TaskUpdate) -> TaskRecord | None:
        record = self._store.get(task_id)
        if record is None:
            return None
        previous_name = record.name
        self._load_record_from_file(record)
        _apply_task_update_fields(record, data)
        self._move_task_dir_if_needed(record, previous_name)
        record.updated_at = _now()
        self._sync_record_to_file(record)
        record.updated_at = _now()
        self._store.save(record)
        self._refresh_cron(record)
        return record

    def delete(self, task_id: str) -> bool:
        record = self._store.get(task_id)
        if record is None:
            return False
        self._unregister_cron(task_id)
        # Cascade delete route rules
        from intent_claw.route.store import RouteStore

        RouteStore().delete_by_task(task_id)
        deleted = self._store.delete(task_id)
        if deleted:
            self._delete_task_dir(record.task_dir)
        return deleted

    def enable(self, task_id: str) -> bool:
        return self.update(task_id, TaskUpdate(enabled=True)) is not None

    def disable(self, task_id: str) -> bool:
        return self.update(task_id, TaskUpdate(enabled=False)) is not None

    # ── Import from TASK.md ──────────────────────────────────────────

    def import_from_file(self, path: Path) -> TaskRecord:
        """Import a task from a TASK.md file into the DB."""
        return self.create(parse_task_file(path))

    # ── Execution ────────────────────────────────────────────────────

    async def run(
        self,
        task_id: str,
        *,
        source_data: str = "",
        executor: ExecutorSpec | dict[str, object] | str | None = None,
        trigger: str = "manual",
        source: str = "",
        channel: str = "task",
        wait: bool = True,
        runtime_location: str | None = None,
        resolved_session_id: str = "",
        skills: list[str] | None = None,
        metadata: dict[str, object] | None = None,
        ioa: IOARequestContext | None = None,
    ) -> dict[str, str]:
        """Execute a task by building an ExecutionRequest and delivering it.

        Returns ``{"task_id": ..., "task_name": ..., "session_id": ...}``.
        """
        if self._gateway is None:
            raise RuntimeError("Execution gateway is not configured")

        task = self._store.get(task_id)
        if task is None:
            raise ValueError(f"Task {task_id!r} not found")
        if runtime_location == "sandbox":
            raise RuntimeError(
                "Task-level sandbox execution is no longer supported. "
                "Run a full sandboxed worker with `aide worker --sandbox`.",
            )

        from intent_claw.session.identity import resolve_task_session_id

        session_id = resolved_session_id or resolve_task_session_id(task)
        # Session metadata (task_id, trigger) will be published as
        # SessionMetadataEvent by AgentLoop at request start.

        request_metadata = strip_execution_metadata(metadata)
        request_metadata["task_md"] = task.task_md

        request = ExecutionRequest(
            source=source or f"task:{task.name}",
            ingress_kind="internal" if channel == "spawn" else "channel",
            channel=channel,
            session_id=session_id,
            content=source_data,
            task_id=task_id,
            publish_outbound=task.publish_outbound,
            executor=(
                executor
                if isinstance(executor, ExecutorSpec)
                else ExecutorSpec.model_validate(executor)
            ),
            trigger=trigger,
            workspace_name=self._workspace,
            task_name=task.name,
            task_pattern=task.pattern,
            resolved_task_session_id=session_id,
            ioa=ioa or IOARequestContext(),
            metadata=request_metadata,
        )
        execution_updates: dict[str, object] = {}
        if runtime_location:
            execution_updates["runtime_location"] = runtime_location
        if skills:
            execution_updates["skills"] = list(
                dict.fromkeys(skill.strip() for skill in skills if skill.strip())
            )
        if execution_updates:
            base = request.execution or PatternExecutionSpec()
            request.execution = base.model_copy(update=execution_updates)
        await self._gateway.deliver(request, workspace=self._workspace, wait=wait)
        return {
            "task_id": task.id,
            "task_name": task.name,
            "session_id": session_id,
        }

    async def run_by_name(
        self,
        name: str,
        *,
        source_data: str = "",
        executor: ExecutorSpec | dict[str, object] | str | None = None,
        trigger: str = "manual",
        source: str = "",
        channel: str = "task",
        wait: bool = True,
        runtime_location: str | None = None,
        resolved_session_id: str = "",
        skills: list[str] | None = None,
        metadata: dict[str, object] | None = None,
        ioa: IOARequestContext | None = None,
    ) -> dict[str, str]:
        """Execute a task by name."""
        task = self._store.get_by_name(self._workspace, name)
        if task is None:
            raise ValueError(
                f"Task {name!r} not found in workspace {self._workspace!r}"
            )
        return await self.run(
            task.id,
            source_data=source_data,
            executor=executor,
            trigger=trigger,
            source=source,
            channel=channel,
            wait=wait,
            runtime_location=runtime_location,
            resolved_session_id=resolved_session_id,
            skills=skills,
            metadata=metadata,
            ioa=ioa,
        )

    # ── Lifecycle ────────────────────────────────────────────────────

    def ensure_default_task(self) -> TaskRecord:
        config_root = self._config_root()
        existing = self._store.get_by_name(self._workspace, DEFAULT_TASK_NAME)
        if existing is not None:
            changed = _backfill_default_task_content(
                existing,
                config_root=config_root,
                workspace_name=self._workspace,
            )
            task_file = _task_file_path(existing.task_dir)
            if task_file is None or not task_file.exists():
                self._ensure_record_task_dir(existing)
                self._sync_record_to_file(existing)
                changed = True
            elif changed:
                self._sync_record_to_file(existing)
            if changed:
                existing.updated_at = _now()
                self._store.save(existing)
            return existing
        return self.create(
            TaskCreate(
            name=DEFAULT_TASK_NAME,
            description=_DEFAULT_TASK_DESCRIPTION,
            task_md=_render_default_task_prompt(
                config_root=config_root,
                workspace_name=self._workspace,
            ),
            )
        )

    def _sync_task_index(self, *, prune_missing: bool) -> TaskReindexStats:
        from intent_claw.route.store import RouteStore

        stats = TaskReindexStats()
        if self._loader is None:
            return stats

        self._loader.discover()
        discovered = self._loader.items()
        existing_records = self._store.list_by_workspace(self._workspace)
        existing_by_dir = {
            _canonical_task_dir_key(record.task_dir): record
            for record in existing_records
            if record.task_dir
        }
        existing_by_name = {record.name: record for record in existing_records}
        seen_ids: set[str] = set()

        for _, (data, task_dir) in discovered.items():
            stats.scanned += 1
            try:
                task_dir_key = _canonical_task_dir_key(task_dir)
                record = existing_by_dir.get(task_dir_key) or existing_by_name.get(
                    data.name
                )
                if record is None:
                    now = _now()
                    record = _record_from_task_create(
                        task_id=uuid4().hex[:12],
                        workspace=self._workspace,
                        task_dir=task_dir,
                        created_at=now,
                        data=data,
                    )
                    self._store.save(record)
                    self._register_cron(record)
                    stats.created += 1
                else:
                    previous_name = record.name
                    changed = _sync_record_from_task_data(
                        record,
                        data,
                        task_dir=task_dir,
                    )
                    if changed:
                        record.updated_at = _now()
                        self._store.save(record)
                        self._refresh_cron(record)
                        stats.updated += 1
                    else:
                        stats.skipped += 1
                    if previous_name != record.name:
                        existing_by_name.pop(previous_name, None)

                seen_ids.add(record.id)
                existing_by_dir[task_dir_key] = record
                existing_by_name[record.name] = record
            except Exception:
                log.exception("Failed to index task from %s", task_dir)
                stats.errors += 1

        if prune_missing:
            route_store = RouteStore()
            for record in existing_records:
                if record.id in seen_ids or record.name == DEFAULT_TASK_NAME:
                    continue
                self._unregister_cron(record.id)
                route_store.delete_by_task(record.id)
                if self._store.delete(record.id):
                    stats.deleted += 1

        return stats

    def reindex(self) -> TaskReindexStats:
        self.ensure_default_task()
        stats = self._sync_task_index(prune_missing=True)
        for task in self.list_tasks():
            if task.cron_expr and task.enabled:
                self._refresh_cron(task)
        return stats

    def startup(self) -> None:
        """Discover TASK.md files, sync with DB, and register cron."""
        self.ensure_default_task()
        self._sync_task_index(prune_missing=False)

        # Register cron for all enabled tasks with cron_expr
        for task in self.list_tasks():
            if task.cron_expr and task.enabled:
                self._refresh_cron(task)
