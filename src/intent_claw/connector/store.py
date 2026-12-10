"""SQLite + file persistence for connector jobs.

Split into two focused stores:
- ConnectorMetadataStore: SQLite-backed job metadata and cursor tracking
- ConnectorResultStore: File-backed large result sets (JSON per job)

ConnectorStore composes both for backward compatibility.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from sqlmodel import Session, select

from intent_claw.store import get_global_engine
from intent_claw.models.db import ConnectorJobRecord, ConnectorCursorRecord
from intent_claw.models.db.global_.connector import CursorStatus
from intent_claw.models.connector import ConnectorEvent, ConnectorJob, EventResult
from intent_claw.workspace.layout import ensure_workspace_layout


class ConnectorMetadataStore:
    """SQLite-backed metadata for connector jobs and dedup cursors."""

    def __init__(self) -> None:
        self._engine = get_global_engine()

    def save_job(self, job: ConnectorJob) -> None:
        row = ConnectorJobRecord(
            id=job.id,
            workspace=str(job.workspace) if hasattr(job, "workspace") else "",
            connector_name=job.connector_name,
            status=job.status.value,
            trigger=job.trigger,
            total_events=job.total_events,
            completed_events=job.completed_events,
            failed_events=job.failed_events,
            created_at=job.created_at,
            started_at=job.started_at,
            completed_at=job.completed_at,
            error=job.error,
        )
        with Session(self._engine) as s:
            s.merge(row)
            s.commit()

    def load_job(self, job_id: str) -> ConnectorJobRecord | None:
        with Session(self._engine) as s:
            return s.get(ConnectorJobRecord, job_id)

    def list_jobs(
        self,
        connector_name: str | None = None,
        status: str | None = None,
        limit: int = 50,
        workspace: str | None = None,
    ) -> list[ConnectorJobRecord]:
        with Session(self._engine) as s:
            stmt = select(ConnectorJobRecord)
            if workspace:
                stmt = stmt.where(ConnectorJobRecord.workspace == workspace)
            if connector_name:
                stmt = stmt.where(ConnectorJobRecord.connector_name == connector_name)
            if status:
                stmt = stmt.where(ConnectorJobRecord.status == status)
            stmt = stmt.order_by(ConnectorJobRecord.created_at.desc()).limit(limit)  # type: ignore[union-attr]
            return list(s.exec(stmt).all())

    # ── Cursor-based dedup ─────────────────────────────────────────────

    def get_cursor(
        self, workspace: Path, connector_name: str, event_key: str
    ) -> ConnectorCursorRecord | None:
        pk = f"{workspace}:{connector_name}:{event_key}"
        with Session(self._engine) as s:
            return s.get(ConnectorCursorRecord, pk)

    def upsert_cursor(
        self,
        workspace: Path,
        connector_name: str,
        event_key: str,
        updated_at: str,
        status: CursorStatus = CursorStatus.SUCCESS,
    ) -> None:
        pk = f"{workspace}:{connector_name}:{event_key}"
        now = datetime.now(timezone.utc).isoformat()
        row = ConnectorCursorRecord(
            id=pk,
            connector_name=connector_name,
            workspace=str(workspace),
            event_key=event_key,
            updated_at=updated_at,
            processed_at=now,
            status=status,
        )
        with Session(self._engine) as s:
            s.merge(row)
            s.commit()

    def filter_new_events(
        self,
        workspace: Path,
        connector_name: str,
        events: list[ConnectorEvent],
    ) -> list[ConnectorEvent]:
        """Return only events that need processing (new or updated since last run)."""
        result: list[ConnectorEvent] = []
        for evt in events:
            if not evt.updated_at:
                result.append(evt)
                continue
            cursor = self.get_cursor(workspace, connector_name, evt.key)
            if cursor is None:
                result.append(evt)
            elif evt.updated_at > cursor.updated_at:
                result.append(evt)
            elif cursor.status != CursorStatus.SUCCESS:
                result.append(evt)
        return result


class ConnectorResultStore:
    """File-backed storage for connector job results (JSON per job)."""

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace

    @property
    def _results_dir(self) -> Path:
        layout = ensure_workspace_layout(self._workspace)
        path = layout.root / "connector_results"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _results_path(self, job_id: str) -> Path:
        return self._results_dir / f"{job_id}.json"

    def save_results(self, job: ConnectorJob) -> None:
        path = self._results_path(job.id)
        payload = [result.model_dump(mode="json") for result in job.results]
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def load_results(
        self,
        job_id: str,
        offset: int = 0,
        limit: int = 50,
    ) -> list[EventResult]:
        path = self._results_path(job_id)
        if not path.exists():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            return []
        rows = payload[offset : offset + limit]
        return [
            EventResult.model_validate(row)
            for row in rows
            if isinstance(row, dict)
        ]


class ConnectorStore:
    """Facade composing metadata (SQLite) and results (file) stores.

    Maintains the original API for backward compatibility while
    delegating to focused sub-stores.
    """

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace
        self.metadata = ConnectorMetadataStore()
        self.results = ConnectorResultStore(workspace)

    # ��─ Job metadata (delegates to ConnectorMetadataStore) ─────────────

    def save_job(self, job: ConnectorJob) -> None:
        self.metadata.save_job(job)

    def load_job(self, job_id: str) -> ConnectorJobRecord | None:
        return self.metadata.load_job(job_id)

    def list_jobs(
        self,
        connector_name: str | None = None,
        status: str | None = None,
        limit: int = 50,
        workspace: str | None = None,
    ) -> list[ConnectorJobRecord]:
        return self.metadata.list_jobs(
            connector_name=connector_name, status=status, limit=limit, workspace=workspace
        )

    # ── Cursor dedup (delegates to ConnectorMetadataStore) ─────────────

    def get_cursor(self, connector_name: str, event_key: str) -> ConnectorCursorRecord | None:
        return self.metadata.get_cursor(self._workspace, connector_name, event_key)

    def upsert_cursor(
        self,
        connector_name: str,
        event_key: str,
        updated_at: str,
        status: CursorStatus = CursorStatus.SUCCESS,
    ) -> None:
        self.metadata.upsert_cursor(self._workspace, connector_name, event_key, updated_at, status)

    def filter_new_events(
        self,
        connector_name: str,
        events: list[ConnectorEvent],
    ) -> list[ConnectorEvent]:
        return self.metadata.filter_new_events(self._workspace, connector_name, events)

    # ── Results (delegates to ConnectorResultStore) ────────────────────

    def save_results(self, job: ConnectorJob) -> None:
        self.results.save_results(job)

    def load_results(
        self,
        job_id: str,
        offset: int = 0,
        limit: int = 50,
    ) -> list[EventResult]:
        return self.results.load_results(job_id, offset=offset, limit=limit)
