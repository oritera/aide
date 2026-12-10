"""SQLite persistence for cron jobs using SQLModel."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlmodel import Session, select

from intent_claw.store import BaseStore, get_global_engine
from intent_claw.models.db import CronJob


class CronStore(BaseStore[CronJob]):
    _model = CronJob

    def __init__(self) -> None:
        super().__init__(get_global_engine())

    def save(
        self, job_id: str, cron_expr: str, prompt: str, name: str,
        workspace: str = "", trigger_type: str = "task",
        task_id: str = "",
    ) -> None:
        row = CronJob(
            id=job_id, workspace=workspace, cron_expr=cron_expr,
            prompt=prompt, name=name, trigger_type=trigger_type,
            task_id=task_id,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self._save(row)

    def delete(self, job_id: str) -> None:
        self._delete(job_id)

    def load_all(self) -> list[CronJob]:
        return self._list_all()

    # Consistent naming aliases (matches TaskStore/WorkspaceStore convention)
    list_all = load_all

    def load_by_workspace(self, workspace: str) -> list[CronJob]:
        with Session(self._engine) as s:
            stmt = select(CronJob).where(CronJob.workspace == workspace)
            return list(s.exec(stmt).all())

    # Consistent naming alias
    list_by_workspace = load_by_workspace
