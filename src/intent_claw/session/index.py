"""Database-backed session index helpers."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from pydantic import BaseModel, ConfigDict
from sqlmodel import Session as SqlSession
from sqlmodel import select

from intent_claw.models.session import Session as SessionModel, SessionStatus
from intent_claw.store import get_workspace_engine, init_workspace_db
from intent_claw.workspace.db import SessionRecord
from intent_claw.workspace.layout import ensure_workspace_layout

log = logging.getLogger(__name__)


class SessionReindexStats(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scanned: int = 0
    created: int = 0
    updated: int = 0
    skipped: int = 0
    errors: int = 0

    def to_dict(self) -> dict[str, int]:
        return self.model_dump()

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _path_mtime_iso(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


class SessionIndexStore:
    """Read/update the derived DB index for workspace sessions."""

    def __init__(self, workspace: Path) -> None:
        self._workspace = workspace
        init_workspace_db(workspace)
        self._engine = get_workspace_engine(workspace)

    def list_session_ids(self) -> list[str]:
        stmt = (
            select(SessionRecord.session_id)
            .order_by(SessionRecord.updated_at.desc(), SessionRecord.created_at.desc())
        )
        with SqlSession(self._engine) as session:
            return list(session.exec(stmt).all())

    def get_session(self, session_id: str, *, check_staleness: bool = True) -> SessionRecord | None:
        with SqlSession(self._engine) as session:
            row = session.get(SessionRecord, session_id)
        if row is None or not check_staleness:
            return row
        jsonl_path = self._session_jsonl_path(session_id)
        if jsonl_path.exists() and row.updated_at:
            file_mtime = _path_mtime_iso(jsonl_path)
            if file_mtime > row.updated_at:
                self._re_derive_single(session_id, jsonl_path)
                with SqlSession(self._engine) as session:
                    row = session.get(SessionRecord, session_id)
        return row

    def _session_jsonl_path(self, session_id: str) -> Path:
        from intent_core.tracing.models import safe_session_name
        layout = ensure_workspace_layout(self._workspace)
        return layout.sessions_root / f"{safe_session_name(session_id)}.jsonl"

    def _re_derive_single(self, session_id: str, jsonl_path: Path) -> None:
        """Re-derive a single session index entry from its JSONL source."""
        from intent_claw.session.manager import SessionManager
        manager = SessionManager(self._workspace)
        metadata = manager.load_single_metadata(session_id)
        if metadata is not None:
            with SqlSession(self._engine) as s:
                self._upsert_from_metadata(s, path=jsonl_path, metadata=metadata)
                s.commit()

    def list_sessions(
        self,
        *,
        channel: str = "",
        source: str = "",
        limit: int | None = None,
    ) -> list[SessionRecord]:
        stmt = select(SessionRecord)
        if channel:
            stmt = stmt.where(SessionRecord.channel == channel)
        if source:
            stmt = stmt.where(SessionRecord.source == source)
        stmt = stmt.order_by(SessionRecord.updated_at.desc(), SessionRecord.created_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        with SqlSession(self._engine) as session:
            return list(session.exec(stmt).all())

    def count_sessions(self) -> int:
        stmt = select(SessionRecord.session_id)
        with SqlSession(self._engine) as session:
            return len(list(session.exec(stmt).all()))

    def list_task_sessions(self, task_id: str) -> list[SessionRecord]:
        stmt = (
            select(SessionRecord)
            .where(SessionRecord.task_id == task_id)
            .order_by(SessionRecord.updated_at.desc(), SessionRecord.created_at.desc())
        )
        with SqlSession(self._engine) as session:
            return list(session.exec(stmt).all())

    def list_task_sessions_resolved(
        self,
        task_id: str,
        *,
        task_name: str = "",
    ) -> list[SessionRecord]:
        _ = task_name
        return self.list_task_sessions(task_id)

    def upsert_from_session(self, session_model: SessionModel) -> None:
        session_id = session_model.id
        now = _now_iso()
        with SqlSession(self._engine) as session:
            row = session.get(SessionRecord, session_id)
            if row is None:
                row = SessionRecord(
                    session_id=session_id,
                    task_id=session_model.task_id or None,
                    source=session_model.trigger or "chat",
                    status=SessionStatus.ACTIVE,
                    created_at=session_model.created_at or now,
                    updated_at=now,
                )
            else:
                if session_model.created_at and not row.created_at:
                    row.created_at = session_model.created_at
                row.updated_at = now

            if session_model.task_id:
                row.task_id = session_model.task_id
            if session_model.trigger:
                row.source = session_model.trigger

            row.set_checkpoints(session_model.checkpoints)
            session.add(row)
            session.commit()

    def register_session(
        self,
        session_id: str,
        *,
        channel: str = "",
        task_id: str | None = None,
        source: str = "chat",
        created_at: str = "",
    ) -> None:
        now = _now_iso()
        with SqlSession(self._engine) as session:
            row = session.get(SessionRecord, session_id)
            if row is None:
                row = SessionRecord(
                    session_id=session_id,
                    channel=channel,
                    task_id=task_id,
                    source=source,
                    status=SessionStatus.ACTIVE,
                    created_at=created_at or now,
                    updated_at=created_at or now,
                )
            else:
                if channel and not row.channel:
                    row.channel = channel
                if task_id and not row.task_id:
                    row.task_id = task_id
                if source and (not row.source or row.source == "chat"):
                    row.source = source
                if created_at and not row.created_at:
                    row.created_at = created_at
                row.updated_at = now
            session.add(row)
            session.commit()

    def update_status(
        self,
        session_id: str,
        *,
        status: str,
        updated_at: str | None = None,
    ) -> None:
        with SqlSession(self._engine) as session:
            row = session.get(SessionRecord, session_id)
            if row is None:
                return
            row.status = status
            row.updated_at = updated_at or _now_iso()
            session.add(row)
            session.commit()

    def delete_session(self, session_id: str) -> bool:
        with SqlSession(self._engine) as session:
            row = session.get(SessionRecord, session_id)
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def latest_checkpoints(
        self,
        session_ids: Iterable[str],
    ) -> dict[str, list[dict[str, object]]]:
        """Return the checkpoints list for each session id, in submission order."""
        ids = [sid for sid in session_ids if sid]
        if not ids:
            return {}
        result: dict[str, list[dict[str, object]]] = {}
        from intent_claw.session.manager import SessionManager

        manager = SessionManager(self._workspace)
        for sid in ids:
            session = manager.load(sid)
            if session is None:
                continue
            if session.checkpoints:
                result[sid] = [cp.model_dump(mode="json") for cp in session.checkpoints]
        return result

    def reindex_from_manager(self, manager) -> SessionReindexStats:
        stats = SessionReindexStats()
        with SqlSession(self._engine) as session:
            for path, metadata in manager.iter_session_metadata():
                stats.scanned += 1
                try:
                    action = self._upsert_from_metadata(session, path=path, metadata=metadata)
                except Exception:
                    log.exception("Failed to reindex session from %s", path)
                    stats.errors += 1
                    continue
                if action == "created":
                    stats.created += 1
                elif action == "updated":
                    stats.updated += 1
                else:
                    stats.skipped += 1
            session.commit()
        return stats

    def _upsert_from_metadata(
        self,
        session: SqlSession,
        *,
        path: Path,
        metadata: dict[str, object],
    ) -> str:
        import json as _json

        session_id = str(metadata.get("id") or path.stem)
        created_at = str(metadata.get("created_at") or "")
        trigger = str(metadata.get("trigger") or "")
        task_id = str(metadata.get("task_id") or "")
        status = str(metadata.get("status") or SessionStatus.ACTIVE)
        raw_checkpoints = metadata.get("checkpoints")
        checkpoints_json = _json.dumps(raw_checkpoints if isinstance(raw_checkpoints, list) else [], ensure_ascii=False)
        updated_at = _path_mtime_iso(path)

        row = session.get(SessionRecord, session_id)
        if row is None:
            session.add(SessionRecord(
                session_id=session_id,
                task_id=task_id or None,
                source=trigger or "chat",
                status=status,
                created_at=created_at or updated_at,
                updated_at=updated_at,
                checkpoints_json=checkpoints_json,
            ))
            return "created"

        changed = False
        if task_id and row.task_id != task_id:
            row.task_id = task_id
            changed = True
        if trigger and row.source != trigger:
            row.source = trigger
            changed = True
        if status and row.status != status:
            row.status = status
            changed = True
        if created_at and row.created_at != created_at:
            row.created_at = created_at
            changed = True
        next_updated_at = row.updated_at or updated_at
        if updated_at and updated_at > next_updated_at:
            next_updated_at = updated_at
        if row.updated_at != next_updated_at:
            row.updated_at = next_updated_at
            changed = True
        if row.checkpoints_json != checkpoints_json:
            row.checkpoints_json = checkpoints_json
            changed = True
        if changed:
            session.add(row)
            return "updated"
        return "skipped"
