"""Aide task identity binding for IOA transport nodes.

The public semantic identity remains ``task.id``. The concrete IOA ``node_id``
is an internal transport detail stored in the global database.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml
from sqlalchemy import inspect, text
from pydantic import BaseModel, ConfigDict
from sqlmodel import SQLModel, Session, select

from intent_claw.lib.markdown import parse_frontmatter, strip_frontmatter
from intent_claw.models.db import TaskIOANodeRecord, WorkspaceIOANodeRecord
from intent_claw.store import get_global_engine


TASK_IOA_NODE_PREFIX = "aide.task."
HUMAN_IOA_NODE_PREFIX = "aide.human."
HANDOFF_IOA_NODE_PREFIX = "aide.handoff."
TASK_FILENAME = "TASK.md"


class TaskIOAMetadata(BaseModel):
    """IOA transport identity stored in TASK.md frontmatter."""

    model_config = ConfigDict(extra="ignore")

    node_id: str = ""
    token: str = ""

    @property
    def complete(self) -> bool:
        return bool(self.node_id and self.token)


def task_ioa_node_name(workspace: str, task_id: str) -> str:
    """Return the canonical IOA node name for an Aide task."""
    return f"{TASK_IOA_NODE_PREFIX}{workspace}.{task_id}"


def human_ioa_node_name(workspace: str) -> str:
    """Return the canonical IOA node name for human workspace actions."""
    workspace = workspace.strip() or "default"
    return f"{HUMAN_IOA_NODE_PREFIX}{workspace}"


def handoff_ioa_node_name(workspace: str) -> str:
    """Return the canonical IOA node name for the workspace handoff receiver."""
    workspace = workspace.strip() or "default"
    return f"{HANDOFF_IOA_NODE_PREFIX}{workspace}"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _task_file_from_dir(task_dir: str | Path | None) -> Path | None:
    if not task_dir:
        return None
    return Path(task_dir) / TASK_FILENAME


def _task_dir_for(workspace: str, task_id: str) -> str:
    from intent_claw.task.store import TaskStore

    record = TaskStore().get(task_id)
    if record is None or record.workspace != workspace:
        return ""
    return record.task_dir


def _resolve_task_id(workspace: str, identity: str) -> str:
    """Resolve a user-facing task identity to the persisted task id."""
    from intent_claw.task.store import TaskStore

    workspace = workspace.strip() or "default"
    identity = identity.strip()
    if not identity:
        return ""
    store = TaskStore()
    record = store.get(identity)
    if record is not None and record.workspace == workspace:
        return record.id
    record = store.get_by_name(workspace, identity)
    if record is not None:
        return record.id
    return identity


def read_task_ioa_metadata(task_dir: str | Path | None) -> TaskIOAMetadata:
    task_file = _task_file_from_dir(task_dir)
    if task_file is None or not task_file.exists():
        return TaskIOAMetadata()
    raw = task_file.read_text(encoding="utf-8")
    ioa_meta = parse_frontmatter(raw).get("ioa")
    if not isinstance(ioa_meta, dict):
        return TaskIOAMetadata()
    return TaskIOAMetadata.model_validate(ioa_meta)


def write_task_ioa_metadata(
    task_dir: str | Path | None,
    metadata: TaskIOAMetadata,
) -> None:
    task_file = _task_file_from_dir(task_dir)
    if task_file is None or not task_file.exists():
        return
    raw = task_file.read_text(encoding="utf-8")
    frontmatter = parse_frontmatter(raw)
    frontmatter["ioa"] = metadata.model_dump(mode="json")
    body = strip_frontmatter(raw)
    rendered = yaml.safe_dump(
        frontmatter,
        allow_unicode=True,
        default_flow_style=False,
        sort_keys=False,
    ).strip()
    task_file.write_text(f"---\n{rendered}\n---\n\n{body.strip()}\n", encoding="utf-8")


class TaskIOANodeStore:
    """Small store for internal task-to-IOA-node mappings."""

    def __init__(self) -> None:
        self._engine = get_global_engine()
        SQLModel.metadata.create_all(
            self._engine,
            tables=[TaskIOANodeRecord.__table__],  # type: ignore[attr-defined]
        )
        _ensure_ioa_identity_schema(self._engine, TaskIOANodeRecord.__tablename__, "ioa_token")

    def get(self, workspace: str, task_id: str) -> TaskIOANodeRecord | None:
        stmt = select(TaskIOANodeRecord).where(
            TaskIOANodeRecord.workspace == workspace,
            TaskIOANodeRecord.task_id == task_id,
        )
        with Session(self._engine) as session:
            return session.exec(stmt).first()

    def get_by_node_id(self, ioa_node_id: str) -> TaskIOANodeRecord | None:
        if not ioa_node_id:
            return None
        stmt = select(TaskIOANodeRecord).where(TaskIOANodeRecord.ioa_node_id == ioa_node_id)
        with Session(self._engine) as session:
            return session.exec(stmt).first()

    def save(
        self,
        workspace: str,
        task_id: str,
        ioa_node_id: str,
        node_name: str,
        ioa_token: str = "",
    ) -> TaskIOANodeRecord:
        now = _now()
        with Session(self._engine) as session:
            record = session.exec(
                select(TaskIOANodeRecord).where(
                    TaskIOANodeRecord.workspace == workspace,
                    TaskIOANodeRecord.task_id == task_id,
                )
            ).first()
            if record is None:
                record = TaskIOANodeRecord(
                    workspace=workspace,
                    task_id=task_id,
                    ioa_node_id=ioa_node_id,
                    ioa_token=ioa_token,
                    node_name=node_name,
                    created_at=now,
                    updated_at=now,
                )
            else:
                record.ioa_node_id = ioa_node_id
                record.node_name = node_name
                if ioa_token:
                    record.ioa_token = ioa_token
                record.updated_at = now
            session.add(record)
            session.commit()
            session.refresh(record)
            return record


class WorkspaceIOANodeStore:
    """Small store for workspace-scoped IOA mechanism node mappings."""

    def __init__(self) -> None:
        self._engine = get_global_engine()
        SQLModel.metadata.create_all(
            self._engine,
            tables=[WorkspaceIOANodeRecord.__table__],  # type: ignore[attr-defined]
        )
        _ensure_ioa_identity_schema(self._engine, WorkspaceIOANodeRecord.__tablename__, "ioa_token")

    def get(self, workspace: str, role: str) -> WorkspaceIOANodeRecord | None:
        stmt = select(WorkspaceIOANodeRecord).where(
            WorkspaceIOANodeRecord.workspace == workspace,
            WorkspaceIOANodeRecord.role == role,
        )
        with Session(self._engine) as session:
            return session.exec(stmt).first()

    def save(
        self,
        workspace: str,
        role: str,
        ioa_node_id: str,
        node_name: str,
        ioa_token: str,
    ) -> WorkspaceIOANodeRecord:
        now = _now()
        with Session(self._engine) as session:
            record = session.exec(
                select(WorkspaceIOANodeRecord).where(
                    WorkspaceIOANodeRecord.workspace == workspace,
                    WorkspaceIOANodeRecord.role == role,
                )
            ).first()
            if record is None:
                record = WorkspaceIOANodeRecord(
                    workspace=workspace,
                    role=role,
                    ioa_node_id=ioa_node_id,
                    ioa_token=ioa_token,
                    node_name=node_name,
                    created_at=now,
                    updated_at=now,
                )
            else:
                record.ioa_node_id = ioa_node_id
                record.ioa_token = ioa_token
                record.node_name = node_name
                record.updated_at = now
            session.add(record)
            session.commit()
            session.refresh(record)
            return record


def _get_store() -> TaskIOANodeStore:
    return TaskIOANodeStore()


def _get_workspace_store() -> WorkspaceIOANodeStore:
    return WorkspaceIOANodeStore()


def _ensure_ioa_identity_schema(engine, table_name: str, column_name: str) -> None:
    inspector = inspect(engine)
    if table_name not in inspector.get_table_names():
        return
    columns = {str(column.get("name")) for column in inspector.get_columns(table_name)}
    if column_name in columns:
        return
    with engine.begin() as conn:
        conn.execute(text(
            f'ALTER TABLE {table_name} ADD COLUMN {column_name} VARCHAR NOT NULL DEFAULT ""'
        ))


async def _valid_registered_identity(
    base_url: str,
    *,
    node_id: str,
    token: str,
    node_name: str,
) -> bool:
    from intent_claw.ioa.client import IOAClient

    client = IOAClient(base_url, token=token)
    try:
        node = await client.get_node(node_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 404):
            return False
        raise
    finally:
        await client.close()
    return node.name == node_name


async def _register_identity(
    base_url: str,
    access_key: str,
    node_name: str,
    *,
    meta: dict[str, Any],
) -> tuple[str, str]:
    from intent_claw.ioa.client import IOAClient

    if not access_key:
        raise RuntimeError("IOA access key is required to register node identity")
    client = IOAClient(base_url)
    try:
        resp = await client.register(access_key, node_name, meta)
    finally:
        await client.close()
    return resp["id"], resp["token"]


async def ensure_task_ioa_node(
    base_url: str,
    access_key: str,
    workspace: str,
    task_id: str,
) -> tuple[str, str]:
    """Ensure the task has an IOA node identity in TASK.md and the DB index."""

    workspace = workspace.strip() or "default"
    task_id = task_id.strip()
    if not task_id:
        raise ValueError("task_id is required to bind an IOA task node")

    node_name = task_ioa_node_name(workspace, task_id)
    store = _get_store()
    task_dir = _task_dir_for(workspace, task_id)

    task_meta = read_task_ioa_metadata(task_dir)
    if task_meta.complete and await _valid_registered_identity(
        base_url,
        node_id=task_meta.node_id,
        token=task_meta.token,
        node_name=node_name,
    ):
        store.save(
            workspace,
            task_id,
            task_meta.node_id,
            node_name,
            ioa_token=task_meta.token,
        )
        return task_meta.node_id, task_meta.token

    existing = store.get(workspace, task_id)
    if existing is not None and existing.ioa_node_id and existing.ioa_token:
        if await _valid_registered_identity(
            base_url,
            node_id=existing.ioa_node_id,
            token=existing.ioa_token,
            node_name=node_name,
        ):
            write_task_ioa_metadata(
                task_dir,
                TaskIOAMetadata(node_id=existing.ioa_node_id, token=existing.ioa_token),
            )
            return existing.ioa_node_id, existing.ioa_token

    node_id, token = await _register_identity(
        base_url,
        access_key,
        node_name,
        meta={"role": "task", "workspace": workspace, "task_id": task_id},
    )
    write_task_ioa_metadata(task_dir, TaskIOAMetadata(node_id=node_id, token=token))
    store.save(workspace, task_id, node_id, node_name, ioa_token=token)
    return node_id, token


async def ensure_workspace_ioa_node(
    base_url: str,
    access_key: str,
    workspace: str,
    *,
    role: str,
    node_name: str,
    meta: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Ensure a workspace-scoped mechanism node has its own IOA token."""
    workspace = workspace.strip() or "default"
    role = role.strip()
    store = _get_workspace_store()
    existing = store.get(workspace, role)
    if existing is not None and existing.ioa_node_id and existing.ioa_token:
        if await _valid_registered_identity(
            base_url,
            node_id=existing.ioa_node_id,
            token=existing.ioa_token,
            node_name=node_name,
        ):
            return existing.ioa_node_id, existing.ioa_token

    node_id, token = await _register_identity(
        base_url,
        access_key,
        node_name,
        meta={"role": role, "workspace": workspace, **(meta or {})},
    )
    store.save(workspace, role, node_id, node_name, token)
    return node_id, token


async def ensure_workspace_human_ioa_node(
    base_url: str,
    access_key: str,
    workspace: str,
    *,
    meta: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Ensure the workspace-level human IOA node exists, return (node_id, token)."""
    workspace = workspace.strip() or "default"
    return await ensure_workspace_ioa_node(
        base_url,
        access_key,
        workspace,
        role="human",
        node_name=human_ioa_node_name(workspace),
        meta={"actor_type": "human", **(meta or {})},
    )


async def ensure_workspace_handoff_ioa_node(
    base_url: str,
    access_key: str,
    workspace: str,
    *,
    meta: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Ensure the workspace-level handoff receiver node exists."""
    workspace = workspace.strip() or "default"
    return await ensure_workspace_ioa_node(
        base_url,
        access_key,
        workspace,
        role="handoff",
        node_name=handoff_ioa_node_name(workspace),
        meta={"actor_type": "mechanism", **(meta or {})},
    )


def resolve_task_ioa_node_id(workspace: str, task_id: str) -> str:
    """Look up a task's registered IOA node_id by task id or task name."""
    workspace = workspace.strip() or "default"
    task_id = _resolve_task_id(workspace, task_id)
    record = _get_store().get(workspace, task_id)
    if record and record.ioa_node_id:
        return record.ioa_node_id
    task_dir = _task_dir_for(workspace, task_id)
    meta = read_task_ioa_metadata(task_dir)
    if meta.node_id:
        _get_store().save(
            workspace,
            task_id,
            meta.node_id,
            task_ioa_node_name(workspace, task_id),
            ioa_token=meta.token,
        )
        return meta.node_id
    return record.ioa_node_id if record and record.ioa_node_id else ""


def resolve_workspace_ioa_token(workspace: str, role: str = "human") -> str:
    """Return the persisted IOA token for a workspace-scoped node role."""
    workspace = workspace.strip() or "default"
    role = role.strip()
    if not role:
        return ""
    record = _get_workspace_store().get(workspace, role)
    return record.ioa_token if record and record.ioa_token else ""


def resolve_task_from_ioa_node(ioa_node_id: str) -> TaskIOANodeRecord | None:
    """Resolve an internal IOA node id back to the Aide task identity."""
    return _get_store().get_by_node_id(ioa_node_id)
