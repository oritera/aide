"""CronScheduler — wraps APScheduler AsyncIOScheduler.

Cron is a scheduling source only. Task jobs are dispatched through the task
execution pipeline, while connector jobs trigger ConnectorManager directly.
"""

import logging
from typing import TYPE_CHECKING

from apscheduler.job import Job
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from intent_claw.models.gateway import CronJobInfo

from .store import CronStore

if TYPE_CHECKING:
    from intent_claw.connector.manager import ConnectorManager
    from intent_claw.ingress.gateway import ExecutionGateway

log = logging.getLogger(__name__)

_VALID_TRIGGER_TYPES = {"task", "connector"}


class CronScheduler:
    def __init__(self, gateway: 'ExecutionGateway | None' = None) -> None:
        self._gateway = gateway
        self._connector_manager: 'ConnectorManager | None' = None
        self._scheduler = AsyncIOScheduler()
        self._store = CronStore()

    def bind(self, gateway: 'ExecutionGateway') -> None:
        """Late-bind the execution gateway (resolves startup ordering)."""
        self._gateway = gateway

    def set_connector_manager(self, cm: 'ConnectorManager | None') -> None:
        """Bind the connector manager used for scheduled connector jobs."""
        self._connector_manager = cm

    async def start(self) -> None:
        for job in self._store.load_all():
            try:
                self._add_to_scheduler(
                    job.cron_expr,
                    job.task_id or job.prompt,
                    job.name,
                    job.id,
                    trigger_type=job.trigger_type,
                    workspace=job.workspace,
                )
            except Exception:
                log.warning("Failed to restore cron job %s", job.id, exc_info=True)
        self._scheduler.start()

    async def stop(self) -> None:
        self._scheduler.shutdown(wait=False)

    def add_job(
        self,
        cron_expr: str,
        prompt: str,
        name: str | None = None,
        *,
        trigger_type: str,
        workspace: str = "",
        job_id: str | None = None,
    ) -> str:
        self._validate_trigger_type(trigger_type)
        job = self._add_to_scheduler(
            cron_expr,
            prompt,
            name or prompt[:40],
            job_id=job_id,
            trigger_type=trigger_type,
            workspace=workspace,
        )
        self._store.save(
            job.id,
            cron_expr,
            prompt,
            job.name,
            workspace=workspace,
            trigger_type=trigger_type,
            task_id=prompt if trigger_type == "task" else "",
        )
        return job.id

    def remove_job(self, job_id: str) -> bool:
        try:
            self._scheduler.remove_job(job_id)
        except Exception:
            pass
        self._store.delete(job_id)
        return True

    def _add_to_scheduler(
        self,
        cron_expr: str,
        prompt: str,
        name: str | None = None,
        job_id: str | None = None,
        trigger_type: str = "task",
        workspace: str = "",
    ) -> Job:
        self._validate_trigger_type(trigger_type)
        fields = cron_expr.strip().split()
        if len(fields) != 5:
            raise ValueError("cron_expr must have 5 fields: minute hour day month day_of_week")
        trigger = CronTrigger(
            minute=fields[0], hour=fields[1], day=fields[2],
            month=fields[3], day_of_week=fields[4],
        )
        job_name = name or prompt[:40]
        kwargs: dict[str, str | bool] = {"name": job_name}
        if job_id is not None:
            kwargs["id"] = job_id
            kwargs["replace_existing"] = True
        return self._scheduler.add_job(
            self._execute,
            trigger,
            args=[prompt, trigger_type, workspace, job_name],
            **kwargs,
        )

    def list_jobs(self, workspace: str = "") -> list[CronJobInfo]:
        """List persisted cron jobs, optionally filtered by workspace."""
        if workspace:
            db_jobs = self._store.load_by_workspace(workspace)
        else:
            db_jobs = self._store.load_all()
        result = []
        for job in db_jobs:
            aps_job = self._scheduler.get_job(job.id)
            # Handle different APScheduler versions
            next_run = "N/A"
            if aps_job:
                try:
                    # Try next_run_time (older versions)
                    if hasattr(aps_job, 'next_run_time') and aps_job.next_run_time:
                        next_run = str(aps_job.next_run_time)
                    # Try next_fire_time (newer versions)
                    elif hasattr(aps_job, 'next_fire_time') and aps_job.next_fire_time:
                        next_run = str(aps_job.next_fire_time)
                except Exception:
                    pass
            result.append(CronJobInfo(
                id=job.id,
                name=job.name,
                next_run=next_run,
                trigger_type=job.trigger_type,
            ))
        return result

    async def _execute(
        self,
        prompt: str,
        trigger_type: str,
        workspace: str = "",
        job_name: str = "",
    ) -> None:
        """Run a scheduled task or connector job."""
        if trigger_type == "connector":
            await self._execute_connector(prompt, workspace=workspace)
        elif trigger_type == "task":
            await self._execute_task(prompt, workspace=workspace, job_name=job_name)
        else:
            log.warning("Unknown trigger_type=%s", trigger_type)

    async def _execute_task(self, task_id: str, *, workspace: str, job_name: str = "") -> None:
        if not self._gateway:
            log.warning("CronScheduler: no ExecutionGateway bound, cannot execute cron job")
            return
        if not workspace:
            log.warning("CronScheduler: cron job has no workspace, skipping")
            return
        trigger = f"cron:{job_name}" if job_name else "cron"
        try:
            from intent_claw.task.manager import TaskManager

            data_root = self._gateway.workspace_manager.resolve_data_root(workspace)
            manager = TaskManager(
                gateway=self._gateway,
                workspace_name=workspace,
                data_root=data_root,
            )
            await manager.run(
                task_id,
                source_data="",
                trigger=trigger,
                source=trigger,
                channel="task",
                wait=True,
            )
        except Exception:
            log.error(
                "Cron task execution failed: ws=%s task_id=%s",
                workspace,
                task_id,
                exc_info=True,
            )

    async def _execute_connector(self, connector_name: str, *, workspace: str) -> None:
        if self._connector_manager is None:
            log.warning("CronScheduler: no ConnectorManager bound, cannot execute connector cron")
            return
        if not workspace:
            log.warning("CronScheduler: cron job has no workspace, skipping")
            return
        try:
            await self._connector_manager.trigger(
                connector_name,
                trigger="scheduled",
                workspace=workspace,
            )
        except Exception:
            log.error(
                "Cron connector execution failed: ws=%s connector=%s",
                workspace,
                connector_name,
                exc_info=True,
            )

    @staticmethod
    def _validate_trigger_type(trigger_type: str) -> None:
        if trigger_type not in _VALID_TRIGGER_TYPES:
            raise ValueError(f"trigger_type must be one of {sorted(_VALID_TRIGGER_TYPES)}")
