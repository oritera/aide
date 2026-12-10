"""BindingStore - Data access layer for binding records."""

from datetime import datetime, timezone

from sqlmodel import Session, select

from intent_claw.models.db import BindingRecord
from intent_claw.store import BaseStore, get_global_engine


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BindingStore(BaseStore[BindingRecord]):
    """Store for (channel, session_id) → workspace bindings."""

    _model = BindingRecord

    def __init__(self) -> None:
        super().__init__(get_global_engine())

    def save_binding(self, workspace: str, channel: str, session_id: str) -> BindingRecord:
        """Save or update a binding. Overwrites existing binding for (channel, session_id)."""
        binding_id = BindingRecord.make_id(channel, session_id)
        record = BindingRecord(
            id=binding_id,
            workspace=workspace,
            channel=channel,
            session_id=session_id,
            created_at=_now(),
        )
        self._save(record)
        return record

    def get_workspace(self, channel: str, session_id: str) -> str | None:
        """Get workspace for (channel, session_id). Returns None if not found."""
        binding_id = BindingRecord.make_id(channel, session_id)
        record = self._get(binding_id)
        return record.workspace if record else None

    def delete_binding(self, channel: str, session_id: str) -> bool:
        """Delete a single binding. Returns True if deleted, False if not found."""
        binding_id = BindingRecord.make_id(channel, session_id)
        return self._delete(binding_id)

    def list_by_workspace(self, workspace: str) -> list[BindingRecord]:
        """List all bindings for a workspace."""
        with Session(self._engine) as s:
            stmt = select(BindingRecord).where(BindingRecord.workspace == workspace)
            return list(s.exec(stmt).all())

    def delete_by_workspace(self, workspace: str) -> int:
        """Delete all bindings for a workspace. Returns count deleted."""
        with Session(self._engine) as s:
            records = list(s.exec(select(BindingRecord).where(BindingRecord.workspace == workspace)).all())
            for record in records:
                s.delete(record)
            s.commit()
            return len(records)
