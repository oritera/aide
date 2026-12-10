"""ConnectorJobExecutor — executes connector jobs through ExecutionGateway."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from intent_claw.models.connector import (
    ConnectorConfig,
    ConnectorEvent,
    ConnectorJob,
    ConnectorJobCompleteEvent,
    ConnectorJobProgressEvent,
    ConnectorJobStartEvent,
    EventResult,
    JobStatus,
)
from intent_claw.models.execution import ExecutionRequest
from intent_claw.models.execution import strip_execution_metadata

if TYPE_CHECKING:
    from intent_core.runtime.event import EventBus
    from intent_claw.ingress.gateway import ExecutionGateway

log = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ConnectorJobExecutor:
    """Execute connector jobs through the unified execution gateway."""

    def __init__(self, gateway: "ExecutionGateway", event_bus: "EventBus") -> None:
        self._gateway = gateway
        self._event_bus = event_bus

    async def run(
        self,
        job: ConnectorJob,
        events: list[ConnectorEvent],
        config: ConnectorConfig,
        *,
        workspace: str = "",
    ) -> ConnectorJob:
        job.status = JobStatus.ACTIVE
        job.total_events = len(events)
        job.started_at = _now_iso()

        self._event_bus.publish(
            ConnectorJobStartEvent(
                job_id=job.id,
                connector_name=job.connector_name,
                total_events=len(events),
            )
        )

        start = time.monotonic()
        try:
            if config.mode == "parallel":
                await self._run_parallel(job, events, config, workspace=workspace)
            else:
                await self._run_sequential(job, events, config, workspace=workspace)
            job.status = JobStatus.COMPLETED if job.failed_events == 0 else JobStatus.FAILED
        except asyncio.CancelledError:
            job.status = JobStatus.CANCELLED
            raise
        except Exception as exc:
            job.status = JobStatus.FAILED
            job.error = str(exc)
        finally:
            job.completed_at = _now_iso()
            duration_ms = int((time.monotonic() - start) * 1000)
            self._event_bus.publish(
                ConnectorJobCompleteEvent(
                    job_id=job.id,
                    connector_name=job.connector_name,
                    status=job.status.value,
                    total=job.total_events,
                    succeeded=job.completed_events - job.failed_events,
                    failed=job.failed_events,
                    duration_ms=duration_ms,
                )
            )

        return job

    async def _run_sequential(
        self,
        job: ConnectorJob,
        events: list[ConnectorEvent],
        config: ConnectorConfig,
        *,
        workspace: str = "",
    ) -> None:
        for i, event in enumerate(events):
            result = await self._execute_one(job, i, event, config, workspace=workspace)
            job.results.append(result)
            job.completed_events += 1
            if result.status == "error":
                job.failed_events += 1
            self._publish_progress(job)
            if config.stop_on_failure and result.status == "error":
                for j in range(i + 1, len(events)):
                    job.results.append(EventResult(index=j, key=events[j].key, status="skipped"))
                break

    async def _run_parallel(
        self,
        job: ConnectorJob,
        events: list[ConnectorEvent],
        config: ConnectorConfig,
        *,
        workspace: str = "",
    ) -> None:
        sem = asyncio.Semaphore(config.concurrency)

        async def _bounded(i: int, ev: ConnectorEvent) -> EventResult:
            async with sem:
                return await self._execute_one(job, i, ev, config, workspace=workspace)

        tasks = [asyncio.create_task(_bounded(i, ev)) for i, ev in enumerate(events)]
        for coro in asyncio.as_completed(tasks):
            result = await coro
            job.results.append(result)
            job.completed_events += 1
            if result.status == "error":
                job.failed_events += 1
            self._publish_progress(job)

    async def _execute_one(
        self,
        job: ConnectorJob,
        index: int,
        event: ConnectorEvent,
        config: ConnectorConfig,
        *,
        workspace: str = "",
    ) -> EventResult:
        start = time.monotonic()
        last_error = ""
        for attempt in range(1 + config.retry):
            try:
                output = await asyncio.wait_for(
                    self._dispatch_event(event, config, index, job_id=job.id, workspace=workspace),
                    timeout=config.timeout_per_event,
                )
                duration_ms = int((time.monotonic() - start) * 1000)
                return EventResult(
                    index=index,
                    key=event.key,
                    status="success",
                    result=str(output) if output else "",
                    duration_ms=duration_ms,
                )
            except asyncio.TimeoutError:
                last_error = f"Timeout after {config.timeout_per_event}s"
            except Exception as exc:
                last_error = str(exc)

            if attempt < config.retry:
                log.warning(
                    "Retry %d/%d for event %d in job %s: %s",
                    attempt + 1,
                    config.retry,
                    index,
                    job.id,
                    last_error,
                )

        duration_ms = int((time.monotonic() - start) * 1000)
        return EventResult(
            index=index,
            key=event.key,
            status="error",
            error=last_error,
            duration_ms=duration_ms,
        )

    async def _dispatch_event(
        self,
        event: ConnectorEvent,
        config: ConnectorConfig,
        index: int,
        *,
        job_id: str = "",
        workspace: str = "",
    ) -> str:
        metadata = dict(event.metadata)
        request_channel = str(metadata.get("ingress_channel") or config.name)
        request_session_id = str(metadata.get("ingress_session_id") or event.key or str(index))
        if job_id:
            metadata.setdefault("job_id", job_id)
        metadata = strip_execution_metadata(metadata)
        result = await self._gateway.deliver(
            ExecutionRequest(
                source=config.name,
                ingress_kind="connector",
                channel=request_channel,
                session_id=request_session_id,
                content=event.content,
                metadata=metadata,
            ),
            workspace=workspace,
        )
        return result.to_markdown() if result else ""

    def _publish_progress(self, job: ConnectorJob) -> None:
        self._event_bus.publish(
            ConnectorJobProgressEvent(
                job_id=job.id,
                completed=job.completed_events,
                total=job.total_events,
                failed=job.failed_events,
            )
        )
