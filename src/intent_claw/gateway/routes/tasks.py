"""Task endpoints — workspace-scoped CRUD and execution."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, Depends, HTTPException

from intent_claw.cron.scheduler import CronScheduler
from intent_claw.gateway.deps import get_cron_scheduler, get_gateway, get_worker_registry, get_workspace_manager
from intent_claw.gateway.skill_selection import resolve_workspace_skill_names
from intent_claw.ingress.gateway import ExecutionGateway
from intent_claw.models.api import MutationResult
from intent_claw.models.checkpoint import Checkpoint
from intent_claw.models.session import SessionStatus
from intent_claw.models.task import (
    PoolItemInfo,
    PoolStatusResponse,
    PoolSubmitRequest,
    TaskCreate,
    TaskInfo,
    TaskRunRequest,
    TaskRunResponse,
    TaskSessionInfo,
    TaskStatus,
    TaskUpdate,
)
from intent_claw.models.route import RouteCreate, RouteInfo, RouteRule
from intent_claw.route.store import RouteStore
from intent_claw.session.index import SessionIndexStore
from intent_claw.task.manager import TaskManager
from intent_claw.workspace.manager import WorkspaceManager
from intent_claw.worker.proxy import WorkerProxy
from intent_claw.worker.registry import WorkerRegistry

if TYPE_CHECKING:
    from intent_claw.workspace.db import SessionRecord
    from intent_claw.task.worker import WorkItem

task_router = APIRouter(tags=["tasks"])


def _enrich_status(
    info: TaskInfo,
    pool_items: list[PoolItemInfo],
    indexed_sessions: list["SessionRecord"] | None = None,
) -> TaskInfo:
    """Derive task status from its active session states. Mutates *info*."""
    for item in pool_items:
        if item.task_id != info.id:
            continue
        if item.status == SessionStatus.ACTIVE:
            info.status = TaskStatus.RUNNING
            info.active_session_id = item.session_id
            return info
        if item.status == SessionStatus.PENDING:
            info.status = TaskStatus.RUNNING
            info.active_session_id = item.session_id
            return info
        if item.status == SessionStatus.SUSPENDED:
            info.status = TaskStatus.HITL
            info.active_session_id = item.session_id
            return info
    for row in indexed_sessions or []:
        if row.status in {SessionStatus.ACTIVE, SessionStatus.PENDING}:
            info.status = TaskStatus.RUNNING
            info.active_session_id = row.session_id
            return info
        if row.status == SessionStatus.SUSPENDED:
            info.status = TaskStatus.HITL
            info.active_session_id = row.session_id
            return info
    info.status = TaskStatus.IDLE
    return info


def _row_checkpoints(row: "SessionRecord") -> list[Checkpoint]:
    return row.get_checkpoints()


def _is_pending_checkpoint(checkpoint: Checkpoint) -> bool:
    return not checkpoint.human_feedback.strip()


def _enrich_checkpoint_counts(info: TaskInfo, data_root) -> TaskInfo:
    """Derive pending checkpoint counts from the session index. Mutates *info*."""
    index_store = SessionIndexStore(data_root)
    pending_count = 0
    pending_session_id = ""
    for row in index_store.list_task_sessions(info.id):
        row_pending_count = sum(1 for cp in _row_checkpoints(row) if _is_pending_checkpoint(cp))
        if row_pending_count and not pending_session_id:
            pending_session_id = row.session_id
        pending_count += row_pending_count
    info.pending_checkpoints = pending_count
    if info.pending_checkpoints > 0 and info.status != TaskStatus.RUNNING:
        info.status = TaskStatus.HITL
        info.active_session_id = pending_session_id or info.active_session_id
    return info


def _get_task_manager(
    name: str,
    mgr: WorkspaceManager,
    gateway: ExecutionGateway,
    cron_scheduler: CronScheduler | None = None,
) -> TaskManager:
    ws = mgr.get_workspace(name)
    if ws is None:
        raise HTTPException(404, f"Workspace '{name}' not found")
    config_root = mgr.resolve_config_root(name)
    return TaskManager(
        gateway,
        workspace_name=name,
        config_root=config_root,
        data_root=mgr.resolve_data_root(name),
        cron_scheduler=cron_scheduler,
    )


def _require_worker_proxy(name: str, registry: WorkerRegistry) -> WorkerProxy:
    conn = registry.get_for_workspace(name)
    if conn is None:
        raise HTTPException(
            409,
            f"No worker connected for workspace '{name}'.",
        )
    return WorkerProxy(name, registry)


def _pool_item_info(item: "WorkItem") -> PoolItemInfo:
    return PoolItemInfo(
        item_id=item.id,
        task_id=item.task_id,
        task_name=item.task_name,
        status=item.status,
        priority=item.priority,
        source_data=item.source_data,
        session_id=item.session_id or "",
        error=item.error or "",
        submitted_at=item.submitted_at,
        started_at=item.started_at or "",
        completed_at=item.completed_at or "",
    )


@task_router.get("/workspaces/{name}/tasks", response_model=list[TaskInfo])
async def list_tasks(
    name: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
    registry: WorkerRegistry = Depends(get_worker_registry),
) -> list[TaskInfo]:
    tm = _get_task_manager(name, mgr, gateway)
    tasks = tm.list_tasks()
    routes = RouteStore()

    pool_items: list[PoolItemInfo] = []
    conn = registry.get_for_workspace(name)
    if conn is not None:
        try:
            proxy = WorkerProxy(name, registry)
            pool_items = await proxy.list_pool_items(limit=100)
        except Exception:
            pass

    infos = []
    data_root = mgr.resolve_data_root(name)
    index_store = SessionIndexStore(data_root)
    for t in tasks:
        task_routes = [
            RouteInfo(id=r.id, task_id=r.task_id, task_name=r.task_name,
                      ingress_kind=r.ingress_kind, source_name=r.source_name,
                      exclusive=r.exclusive, priority=r.priority,
                      enabled=r.enabled)
            for r in routes.list_by_task(t.id)
        ]
        info = _enrich_status(
            t.to_info(routes=task_routes),
            pool_items,
            index_store.list_task_sessions(t.id),
        )
        info = _enrich_checkpoint_counts(info, data_root)
        infos.append(info)
    return infos


@task_router.post("/workspaces/{name}/tasks", response_model=MutationResult)
async def create_task(
    name: str,
    body: TaskCreate,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
    cron: CronScheduler = Depends(get_cron_scheduler),
) -> MutationResult:
    tm = _get_task_manager(name, mgr, gateway, cron_scheduler=cron)
    try:
        record = tm.create(body)
    except ValueError as e:
        raise HTTPException(409, str(e))

    # Batch-create routes submitted with the task
    if body.routes:
        from uuid import uuid4
        from datetime import datetime, timezone
        route_store = RouteStore()
        for route_body in body.routes:
            rule = RouteRule(
                id=uuid4().hex[:12],
                workspace=name,
                task_id=record.id,
                task_name=record.name,
                ingress_kind=route_body.ingress_kind,
                source_name=route_body.source_name,
                exclusive=route_body.exclusive,
                priority=route_body.priority,
                enabled=True,
                created_at=datetime.now(timezone.utc).isoformat(),
            )
            route_store.save(rule)

    return MutationResult(ok=True, id=record.id)


@task_router.get("/workspaces/{name}/tasks/{task_id}", response_model=TaskInfo)
async def get_task(
    name: str,
    task_id: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
    registry: WorkerRegistry = Depends(get_worker_registry),
) -> TaskInfo:
    tm = _get_task_manager(name, mgr, gateway)
    record = tm.get(task_id)
    if record is None:
        raise HTTPException(404, f"Task '{task_id}' not found")
    pool_items: list[PoolItemInfo] = []
    conn = registry.get_for_workspace(name)
    if conn is not None:
        try:
            proxy = WorkerProxy(name, registry)
            pool_items = await proxy.list_pool_items(limit=100)
        except Exception:
            pass
    index_store = SessionIndexStore(mgr.resolve_data_root(name))
    info = _enrich_status(record.to_info(), pool_items, index_store.list_task_sessions(record.id))
    return _enrich_checkpoint_counts(info, mgr.resolve_data_root(name))


@task_router.put("/workspaces/{name}/tasks/{task_id}", response_model=MutationResult)
async def update_task(
    name: str,
    task_id: str,
    body: TaskUpdate,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
    cron: CronScheduler = Depends(get_cron_scheduler),
) -> MutationResult:
    tm = _get_task_manager(name, mgr, gateway, cron_scheduler=cron)
    record = tm.update(task_id, body)
    if record is None:
        raise HTTPException(404, f"Task '{task_id}' not found")
    return MutationResult(ok=True, id=task_id)


@task_router.delete("/workspaces/{name}/tasks/{task_id}", response_model=MutationResult)
async def delete_task(
    name: str,
    task_id: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
    cron: CronScheduler = Depends(get_cron_scheduler),
) -> MutationResult:
    tm = _get_task_manager(name, mgr, gateway, cron_scheduler=cron)
    deleted = tm.delete(task_id)
    if not deleted:
        raise HTTPException(404, f"Task '{task_id}' not found")
    return MutationResult(ok=True, id=task_id)


@task_router.post("/workspaces/{name}/tasks/{task_id}/run", response_model=TaskRunResponse)
async def run_task(
    name: str,
    task_id: str,
    body: TaskRunRequest | None = None,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
) -> TaskRunResponse:
    tm = _get_task_manager(name, mgr, gateway)
    task = tm._store.get(task_id)
    if task is None:
        raise HTTPException(404, f"Task {task_id!r} not found")
    if not task.enabled:
        raise HTTPException(
            409,
            f"Task {task.name!r} is disabled. Enable it before running.",
        )
    source_data = body.source_data if body else ""
    try:
        skills = resolve_workspace_skill_names(mgr, name, body.skills if body else [])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    executor = body.executor if body else None
    metadata = body.metadata if body else None
    try:
        result = await tm.run(
            task_id,
            source_data=source_data,
            executor=executor,
            trigger="manual",
            wait=False,
            skills=skills,
            metadata=metadata,
        )
    except ValueError as e:
        raise HTTPException(404, str(e))
    except TimeoutError as e:
        raise HTTPException(503, str(e))
    return TaskRunResponse(
        session_id=result["session_id"],
        detail="Task accepted and running in background",
    )


@task_router.get("/workspaces/{name}/pool/status", response_model=PoolStatusResponse)
async def get_pool_status(
    name: str,
    registry: WorkerRegistry = Depends(get_worker_registry),
) -> PoolStatusResponse:
    proxy = _require_worker_proxy(name, registry)
    return await proxy.pool_status()


@task_router.get("/workspaces/{name}/pool/items", response_model=list[PoolItemInfo])
async def list_pool_items(
    name: str,
    status: str = "",
    limit: int = 20,
    registry: WorkerRegistry = Depends(get_worker_registry),
) -> list[PoolItemInfo]:
    proxy = _require_worker_proxy(name, registry)
    return await proxy.list_pool_items(status=status, limit=limit)


@task_router.post("/workspaces/{name}/pool/items", response_model=MutationResult)
async def submit_pool_item(
    name: str,
    body: PoolSubmitRequest,
    registry: WorkerRegistry = Depends(get_worker_registry),
) -> MutationResult:
    proxy = _require_worker_proxy(name, registry)
    return await proxy.submit_pool_item(body)


@task_router.post("/workspaces/{name}/pool/items/{item_id}/cancel", response_model=MutationResult)
async def cancel_pool_item(
    name: str,
    item_id: str,
    registry: WorkerRegistry = Depends(get_worker_registry),
) -> MutationResult:
    proxy = _require_worker_proxy(name, registry)
    return await proxy.cancel_pool_item(item_id)


@task_router.put("/workspaces/{name}/tasks/{task_id}/enable", response_model=MutationResult)
async def enable_task(
    name: str,
    task_id: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
    cron: CronScheduler = Depends(get_cron_scheduler),
) -> MutationResult:
    tm = _get_task_manager(name, mgr, gateway, cron_scheduler=cron)
    ok = tm.enable(task_id)
    if not ok:
        raise HTTPException(404, f"Task '{task_id}' not found")
    return MutationResult(ok=True, id=task_id)


@task_router.put("/workspaces/{name}/tasks/{task_id}/disable", response_model=MutationResult)
async def disable_task(
    name: str,
    task_id: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
    cron: CronScheduler = Depends(get_cron_scheduler),
) -> MutationResult:
    tm = _get_task_manager(name, mgr, gateway, cron_scheduler=cron)
    ok = tm.disable(task_id)
    if not ok:
        raise HTTPException(404, f"Task '{task_id}' not found")
    return MutationResult(ok=True, id=task_id)


@task_router.get("/workspaces/{name}/tasks/{task_id}/sessions", response_model=list[TaskSessionInfo])
async def list_task_sessions(
    name: str,
    task_id: str,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
) -> list[TaskSessionInfo]:
    tm = _get_task_manager(name, mgr, gateway)
    record = tm.get(task_id)
    if record is None:
        raise HTTPException(404, f"Task '{task_id}' not found")
    data_root = mgr.resolve_data_root(name)
    index_store = SessionIndexStore(data_root)
    rows = index_store.list_task_sessions(task_id)

    matched: list[TaskSessionInfo] = []
    for row in rows:
        matched.append(
            TaskSessionInfo(
                session_id=row.session_id,
                status=row.status,
                trigger=row.source,
                created_at=row.created_at,
                checkpoints=_row_checkpoints(row),
            )
        )
    return matched


# ── Route rules (Layer 2 task routing) ────────────────────────────


@task_router.get("/workspaces/{name}/tasks/{task_id}/routes")
async def list_task_routes(name: str, task_id: str):
    store = RouteStore()
    rules = store.list_by_task(task_id)
    return {
        "routes": [
            RouteInfo(
                id=r.id, task_id=r.task_id, task_name=r.task_name,
                ingress_kind=r.ingress_kind, source_name=r.source_name,
                exclusive=r.exclusive, priority=r.priority,
                enabled=r.enabled,
            )
            for r in rules
        ],
        "task_id": task_id,
    }


@task_router.post("/workspaces/{name}/tasks/{task_id}/routes")
async def add_task_route(
    name: str,
    task_id: str,
    body: RouteCreate,
    mgr: WorkspaceManager = Depends(get_workspace_manager),
    gateway: ExecutionGateway = Depends(get_gateway),
):
    tm = _get_task_manager(name, mgr, gateway)
    task = tm.get(task_id)
    if task is None:
        raise HTTPException(404, f"Task '{task_id}' not found")

    from uuid import uuid4
    from datetime import datetime, timezone

    rule = RouteRule(
        id=uuid4().hex[:12],
        workspace=name,
        task_id=task_id,
        task_name=task.name,
        ingress_kind=body.ingress_kind,
        source_name=body.source_name,
        exclusive=body.exclusive,
        priority=body.priority,
        created_at=datetime.now(timezone.utc).isoformat(),
    )
    RouteStore().save(rule)
    return {"created": True, "id": rule.id}


@task_router.delete("/workspaces/{name}/tasks/{task_id}/routes/{route_id}")
async def delete_task_route(name: str, task_id: str, route_id: str):
    store = RouteStore()
    deleted = store.delete(route_id)
    if not deleted:
        raise HTTPException(404, f"Route '{route_id}' not found")
    return {"deleted": True, "id": route_id}
