"""SQLite persistence for tasks using SQLModel."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Session, select

from intent_claw.models.task import TaskRecord, TaskUpdate
from intent_claw.store import BaseStore, get_global_engine
from intent_claw.task.resource_refs import canonicalize_task_evaluate_config


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskStore(BaseStore[TaskRecord]):
    _model = TaskRecord

    def __init__(self) -> None:
        super().__init__(get_global_engine())

    def save(self, record: TaskRecord) -> None:
        self._save(record)

    def get(self, task_id: str) -> TaskRecord | None:
        return self._get(task_id)

    def get_by_name(self, workspace: str, name: str) -> TaskRecord | None:
        with Session(self._engine) as s:
            stmt = select(TaskRecord).where(
                TaskRecord.workspace == workspace,
                TaskRecord.name == name,
            )
            return s.exec(stmt).first()

    def list_by_workspace(self, workspace: str) -> list[TaskRecord]:
        with Session(self._engine) as s:
            stmt = select(TaskRecord).where(TaskRecord.workspace == workspace)
            return list(s.exec(stmt).all())

    def list_all(self) -> list[TaskRecord]:
        return self._list_all()

    def update(self, task_id: str, data: TaskUpdate) -> TaskRecord | None:
        record = self._get(task_id)
        if record is None:
            return None
        payload = data.model_dump(exclude_none=True)
        for key, value in payload.items():
            setattr(record, key, value)

        evaluate_fields = {
            "default_evaluate_mode",
            "default_evaluate_resources",
            "node_evaluate_modes",
            "node_evaluate_resources",
        }
        if evaluate_fields.intersection(payload):
            evaluate_config = canonicalize_task_evaluate_config(
                default_evaluate_mode=record.default_evaluate_mode,
                default_evaluate_resources=record.default_evaluate_resources,
                node_evaluate_modes=record.node_evaluate_modes,
                node_evaluate_resources=record.node_evaluate_resources,
            )
            record.default_evaluate_mode = evaluate_config.default_evaluate_mode
            record.default_evaluate_resources = evaluate_config.default_evaluate_resources
            record.node_evaluate_modes = evaluate_config.node_evaluate_modes
            record.node_evaluate_resources = evaluate_config.node_evaluate_resources

        record.updated_at = _now()
        self._save(record)
        return record

    def delete(self, task_id: str) -> bool:
        return self._delete(task_id)

    def enable(self, task_id: str) -> bool:
        return self._set_field(task_id, "enabled", True)

    def disable(self, task_id: str) -> bool:
        return self._set_field(task_id, "enabled", False)

    def update_last_run(
        self,
        task_id: str,
        *,
        success: bool = True,
        error: str | None = None,
    ) -> None:
        record = self._get(task_id)
        if record is None:
            return
        record.last_run_at = _now()
        record.run_count += 1
        if not success:
            record.error_count += 1
            record.last_error = error
        else:
            record.last_error = None
        record.updated_at = _now()
        self._save(record)
