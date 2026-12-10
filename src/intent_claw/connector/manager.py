"""ConnectorManager — ingress lifecycle: discover, fetch, create jobs, persist results."""

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from intent_claw.connector.base import BaseConnector
from intent_claw.connector.executor import ConnectorJobExecutor
from intent_claw.connector.loader import ConnectorLoader
from intent_claw.connector.store import ConnectorStore, CursorStatus
from intent_claw.hooks.dispatcher import HookDispatcher
from intent_claw.models.connector import (
    ConnectorInfo,
    ConnectorJob,
    EventResult,
    JobInfo,
    JobStatus,
)
from intent_claw.models.hooks import HookAction, HookEvent

if TYPE_CHECKING:
    from intent_core.runtime.event import EventBus
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.hooks.dispatcher import HookDispatcher
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.workspace.manager import WorkspaceManager

log = logging.getLogger(__name__)


def _sanitize_filename(key: str) -> str:
    """Sanitize a key for safe use as a filename."""
    return key.replace("/", "_").replace("\\", "_").replace(":", "_")


class _ConnectorRuntime(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    config_root: Path
    data_root: Path
    loader: ConnectorLoader
    store: ConnectorStore
    hooks: HookDispatcher | None


class ConnectorManager:
    def __init__(
        self,
        resource_root: Path,
        event_bus: 'EventBus',
        gateway: 'ExecutionGateway',
        cron_scheduler: 'CronScheduler',
        *,
        data_root: Path | None = None,
        wm: 'WorkspaceManager | None' = None,
        hooks: 'HookDispatcher | None' = None,
    ) -> None:
        self._resource_root = resource_root
        self._data_root = data_root or resource_root
        self._loader = ConnectorLoader(resource_root)
        self._store = ConnectorStore(self._data_root)
        self._executor = ConnectorJobExecutor(gateway, event_bus)
        self._cron = cron_scheduler
        self._event_bus = event_bus
        self._hooks = hooks
        self._wm = wm
        self._runtime_cache: dict[str, _ConnectorRuntime] = {}
        self._active_jobs: dict[str, ConnectorJob] = {}
        self._active_job_workspaces: dict[str, str] = {}
        self._job_tasks: dict[str, asyncio.Task[None]] = {}
        self._cron_job_ids: list[str] = []

    async def start(self) -> None:
        """Discover connectors for the default context."""
        self.reload()

    async def stop(self) -> None:
        """Cancel all active jobs and remove cron registrations."""
        for job_id in self._cron_job_ids:
            self._cron.remove_job(job_id)
        self._cron_job_ids.clear()

        for job_id, task in list(self._job_tasks.items()):
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as e:
                log.debug("Unexpected error stopping job %s: %s", job_id, e)
        self._job_tasks.clear()
        self._active_jobs.clear()
        self._active_job_workspaces.clear()
        self._runtime_cache.clear()

    def _default_runtime(self) -> _ConnectorRuntime:
        return _ConnectorRuntime(
            config_root=self._resource_root,
            data_root=self._data_root,
            loader=self._loader,
            store=self._store,
            hooks=self._hooks,
        )

    def _workspace_runtime(self, workspace: str, *, reload: bool = False) -> _ConnectorRuntime:
        if not workspace or self._wm is None:
            if reload:
                self._loader.discover()
            return self._default_runtime()

        cached = self._runtime_cache.get(workspace)
        if cached is not None and not reload:
            return cached

        from intent_claw.hooks import load_hooks

        config_root = self._wm.resolve_config_root(workspace)
        data_root = self._wm.resolve_data_root(workspace)
        if config_root == self._resource_root and data_root == self._data_root:
            if reload:
                self._loader.discover()
            hooks = self._hooks or load_hooks(config_root)
            runtime = _ConnectorRuntime(
                config_root=config_root,
                data_root=data_root,
                loader=self._loader,
                store=self._store,
                hooks=hooks,
            )
            self._runtime_cache[workspace] = runtime
            return runtime

        loader = ConnectorLoader(config_root)
        loader.discover()
        runtime = _ConnectorRuntime(
            config_root=config_root,
            data_root=data_root,
            loader=loader,
            store=ConnectorStore(data_root),
            hooks=load_hooks(config_root),
        )
        self._runtime_cache[workspace] = runtime
        return runtime

    def _runtime_for(self, workspace: str = "") -> _ConnectorRuntime:
        if workspace and self._wm is not None:
            return self._workspace_runtime(workspace)
        return self._default_runtime()

    def _workspace_id_for(self, workspace: str = "") -> str:
        return str(self._runtime_for(workspace).data_root)

    def _job_visible_in_workspace(self, job_id: str, workspace: str = "") -> bool:
        if not workspace:
            return True
        return self._active_job_workspaces.get(job_id) == self._workspace_id_for(workspace)

    async def _trigger_from_cron(self, name: str, *, workspace: str = "") -> None:
        """Called by CronScheduler when a connector's cron fires."""
        try:
            job = await self.trigger(name, trigger="scheduled", workspace=workspace)
            log.info("Cron triggered connector %s: job %s (ws=%s)", name, job.id, workspace)
        except Exception as exc:
            log.error("Cron trigger failed for connector %s: %s", name, exc)

    def get_connector(self, name: str, *, workspace: str = "") -> BaseConnector | None:
        return self._runtime_for(workspace).loader.get(name)

    async def trigger(
        self, name: str, trigger: Literal["manual", "scheduled"] = "manual",
        *, workspace: str = "",
    ) -> ConnectorJob:
        """Create and start a job for the named connector."""
        runtime = self._runtime_for(workspace)
        connector = runtime.loader.get(name)
        if connector is None:
            raise ValueError(f"Connector '{name}' not found")

        job = ConnectorJob(
            id=uuid.uuid4().hex[:12],
            connector_name=name,
            trigger=trigger,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        self._active_jobs[job.id] = job
        self._active_job_workspaces[job.id] = str(runtime.data_root)
        task = asyncio.create_task(
            self._run_job(job, connector, runtime=runtime, workspace=workspace),
        )
        self._job_tasks[job.id] = task
        return job

    @staticmethod
    def _build_hook_payload(
        connector_name: str,
        workspace: str,
        job: ConnectorJob,
        events: list | None = None,
        **extra: object,
    ) -> dict:
        """Build a hook payload with optional metadata flattening from first event."""
        payload: dict = {
            "connector": connector_name,
            "workspace": workspace,
            "job_id": job.id,
            **extra,
        }
        if events is not None:
            payload["events"] = [e.model_dump(mode="json") for e in events]
        if events and events[0].metadata:
            for key, value in events[0].metadata.items():
                if key not in payload:
                    payload[key] = value
        return payload

    async def _run_job(
        self,
        job: ConnectorJob,
        connector: BaseConnector,
        *,
        runtime: _ConnectorRuntime,
        workspace: str = "",
    ) -> None:
        events = []
        hooks = runtime.hooks
        try:
            events = await connector.fetch()

            # ── BEFORE hook (via HookDispatcher) ──
            if hooks:
                before_payload = self._build_hook_payload(
                    connector.config.name, workspace, job, events=events,
                )
                hook_result = await hooks.dispatch(
                    HookEvent.BEFORE_CONNECTOR_JOB,
                    before_payload,
                )
                if hook_result.action == HookAction.BLOCK:
                    job.status = JobStatus.CANCELLED
                    job.error = f"Blocked by hook: {hook_result.reason}"
                    job.completed_at = datetime.now(timezone.utc).isoformat()
                    runtime.store.save_job(job)
                    return
                if hook_result.data:
                    workspace = hook_result.data.get("workspace", workspace)

            runtime = self._runtime_for(workspace)
            self._active_job_workspaces[job.id] = str(runtime.data_root)

            # Dedup: skip events that haven't changed since last successful run
            events = runtime.store.filter_new_events(connector.config.name, events)
            if not events:
                log.info("No new events for connector %s, skipping", job.connector_name)
                job.status = JobStatus.COMPLETED
                job.completed_at = datetime.now(timezone.utc).isoformat()
                runtime.store.save_job(job)
                return

            job = await self._executor.run(
                job,
                events,
                connector.config,
                workspace=workspace,
            )

            runtime.store.save_job(job)
            runtime.store.save_results(job)
            self._write_session_markdown(job, runtime.data_root)

            try:
                await connector.on_complete(job)
            except Exception as exc:
                log.warning("on_complete callback error for %s: %s", job.connector_name, exc)

            now_str = datetime.now(timezone.utc).isoformat()
            for result in job.results:
                event = next((evt for evt in events if evt.key == result.key), None)
                if event and event.updated_at:
                    runtime.store.upsert_cursor(
                        connector.config.name,
                        result.key,
                        updated_at=now_str,
                        status=CursorStatus.SUCCESS if result.status == "success" else CursorStatus.ERROR,
                    )

        except asyncio.CancelledError:
            job.status = JobStatus.CANCELLED
            job.completed_at = datetime.now(timezone.utc).isoformat()
            runtime.store.save_job(job)
        except Exception as exc:
            job.status = JobStatus.FAILED
            job.error = str(exc)
            job.completed_at = datetime.now(timezone.utc).isoformat()
            runtime.store.save_job(job)
            log.error("Job %s failed: %s", job.id, exc)
        finally:
            # ── AFTER hook (via HookDispatcher) ──
            if hooks:
                try:
                    after_payload = self._build_hook_payload(
                        connector.config.name, workspace, job,
                        events=events if events else None,
                        status=job.status.value,
                        error=job.error or "",
                    )
                    await hooks.dispatch(
                        HookEvent.AFTER_CONNECTOR_JOB,
                        after_payload,
                    )
                except Exception as exc:
                    log.warning("AFTER_CONNECTOR_JOB hook error: %s", exc)
            self._job_tasks.pop(job.id, None)

    # ── Markdown session output ───────────────────────────────────────

    def _write_session_markdown(self, job: ConnectorJob, data_root: Path) -> None:
        write_session_markdown(data_root, job)

    # ── Query methods ─────────────────────────────────────────────────

    async def cancel_job(self, job_id: str, *, workspace: str = "") -> bool:
        """Cancel an active job."""
        if not self._job_visible_in_workspace(job_id, workspace):
            return False
        task = self._job_tasks.get(job_id)
        if task is None:
            return False
        task.cancel()
        return True

    def get_job(self, job_id: str, *, workspace: str = "") -> JobInfo | None:
        """Get job info from active jobs or store."""
        active = self._active_jobs.get(job_id)
        if active is not None and self._job_visible_in_workspace(job_id, workspace):
            return active.to_info()

        record = self._store.load_job(job_id)
        if record is None:
            return None
        if workspace and record.workspace != self._workspace_id_for(workspace):
            return None
        return record.to_info()

    def list_jobs(
        self,
        connector_name: str | None = None,
        status: str | None = None,
        limit: int = 50,
        *,
        workspace: str = "",
    ) -> list[JobInfo]:
        workspace_id = self._workspace_id_for(workspace) if workspace else None
        records = self._store.list_jobs(
            connector_name=connector_name,
            status=status,
            limit=limit,
            workspace=workspace_id,
        )
        return [record.to_info() for record in records]

    def list_connectors(self, *, workspace: str = "") -> list[ConnectorInfo]:
        return self._runtime_for(workspace).loader.list_connectors()

    def reload(self, workspace: str = "") -> None:
        """Re-discover connectors from the active runtime root."""
        self._workspace_runtime(workspace, reload=True)

    def get_job_results(
        self,
        job_id: str,
        offset: int = 0,
        limit: int = 50,
        *,
        workspace: str = "",
    ) -> list[EventResult]:
        """Read per-event results from active job or workspace DB."""
        active = self._active_jobs.get(job_id)
        if active is not None and self._job_visible_in_workspace(job_id, workspace):
            return list(active.results[offset : offset + limit])

        record = self._store.load_job(job_id)
        if record is None:
            return []
        if workspace and record.workspace != self._workspace_id_for(workspace):
            return []

        store = ConnectorStore(Path(record.workspace))
        return store.load_results(job_id, offset, limit)


# ── Standalone markdown export (usable from CLI without ConnectorManager) ──


def write_session_markdown(workspace: Path, job: ConnectorJob) -> None:
    """Generate human-readable markdown files in sessions/{connector}/{date}_{job_id}/."""
    if not job.results:
        return

    try:
        dt = datetime.fromisoformat(job.created_at)
        date_str = dt.strftime("%Y-%m-%d_%H%M%S")
    except (ValueError, TypeError):
        date_str = "unknown"

    session_dir = (
        workspace / "sessions" / job.connector_name / f"{date_str}_{job.id}"
    )
    session_dir.mkdir(parents=True, exist_ok=True)

    for r in job.results:
        safe_key = _sanitize_filename(r.key)
        filename = f"{safe_key}.md" if safe_key else f"event_{r.index}.md"
        _write_result_md(session_dir / filename, r, job)

    _write_report_md(session_dir / "_report.md", job)

    log.info("Session markdown written: %s (%d files)", session_dir, len(job.results) + 1)


def _write_result_md(path: Path, r: EventResult, job: ConnectorJob) -> None:
    lines = [
        f"# {r.key or f'Event {r.index}'}",
        "",
        f"> **Connector:** {job.connector_name} | "
        f"**Job:** {job.id} | "
        f"**Status:** {r.status} | "
        f"**Duration:** {r.duration_ms}ms",
        "",
        "---",
        "",
    ]
    if r.status == "error":
        lines.append(f"**Error:** {r.error}")
    elif r.result:
        lines.append(r.result)
    else:
        lines.append("*No output.*")
    lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")


def _write_report_md(path: Path, job: ConnectorJob) -> None:
    succeeded = sum(1 for r in job.results if r.status == "success")
    failed = sum(1 for r in job.results if r.status == "error")
    skipped = sum(1 for r in job.results if r.status == "skipped")

    lines = [
        f"# {job.connector_name} — Job Report",
        "",
        "| Field | Value |",
        "|-------|-------|",
        f"| **Job ID** | `{job.id}` |",
        f"| **Trigger** | {job.trigger} |",
        f"| **Created** | {job.created_at} |",
        f"| **Completed** | {job.completed_at or 'N/A'} |",
        f"| **Status** | {job.status.value} |",
        f"| **Total** | {job.total_events} |",
        f"| **Succeeded** | {succeeded} |",
        f"| **Failed** | {failed} |",
        f"| **Skipped** | {skipped} |",
        "",
        "## Results",
        "",
        "| # | Key | Status | Duration | File |",
        "|---|-----|--------|----------|------|",
    ]
    for r in job.results:
        safe_key = _sanitize_filename(r.key)
        filename = f"{safe_key}.md" if safe_key else f"event_{r.index}.md"
        lines.append(
            f"| {r.index} | {r.key} | {r.status} | {r.duration_ms}ms | [{filename}]({filename}) |"
        )
    lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")
