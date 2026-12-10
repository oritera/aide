"""SQLite persistence for workspace records using SQLModel."""

from datetime import datetime, timezone

from sqlmodel import Session, select

from intent_claw.models.types import JsonObject
from intent_claw.store import BaseStore, get_global_engine
from intent_claw.models.db import WorkspaceRecord, ResourceRecord


class WorkspaceStore(BaseStore[WorkspaceRecord]):
    _model = WorkspaceRecord

    def __init__(self) -> None:
        super().__init__(get_global_engine())

    def save(self, record: WorkspaceRecord) -> None:
        now = datetime.now(timezone.utc).isoformat()
        if not record.created_at:
            record.created_at = now
        record.updated_at = now
        self._save(record)

    def get(self, name: str) -> WorkspaceRecord | None:
        return self._get(name)

    def list_all(self) -> list[WorkspaceRecord]:
        return self._list_all()

    def delete(self, name: str) -> bool:
        return self._delete(name)

    def set_enabled(self, name: str, enabled: bool) -> None:
        with Session(self._engine) as s:
            row = s.get(WorkspaceRecord, name)
            if row is None:
                return
            row.enabled = enabled
            row.updated_at = datetime.now(timezone.utc).isoformat()
            s.add(row)
            s.commit()


# ── Global resource index ────────────────────────────────────────────


class ResourceStore(BaseStore[ResourceRecord]):
    _model = ResourceRecord

    def __init__(self) -> None:
        super().__init__(get_global_engine())

    def save(self, record: ResourceRecord) -> None:
        now = datetime.now(timezone.utc).isoformat()
        if not record.created_at:
            record.created_at = now
        record.updated_at = now
        self._save(record)

    def get(self, resource_id: str) -> ResourceRecord | None:
        return self._get(resource_id)

    def list_by_type(self, type: str) -> list[ResourceRecord]:
        with Session(self._engine) as s:
            return list(s.exec(select(ResourceRecord).where(ResourceRecord.type == type)).all())

    def delete(self, resource_id: str) -> bool:
        return self._delete(resource_id)

    def typed(self, type_prefix: str) -> 'TypedResourceAccessor':
        """Create a typed accessor that auto-prefixes resource IDs."""
        return TypedResourceAccessor(self, type_prefix)


# ── Typed resource accessor ──────────────────────────────────────────


class TypedResourceAccessor:
    """Convenience wrapper that auto-prefixes resource IDs with a type string."""

    def __init__(self, store: ResourceStore, type_prefix: str) -> None:
        self._store = store
        self._type = type_prefix

    def save(self, name: str, config_dict: JsonObject) -> None:
        import json
        self._store.save(ResourceRecord(
            id=f"{self._type}:{name}", type=self._type,
            name=name, description=str(config_dict.get("description", "")),
            metadata_json=json.dumps(config_dict),
        ))

    def get(self, name: str) -> JsonObject | None:
        import json
        record = self._store.get(f"{self._type}:{name}")
        if record is None:
            return None
        payload = json.loads(record.metadata_json)
        return payload if isinstance(payload, dict) else None

    def list_all(self) -> list[ResourceRecord]:
        return self._store.list_by_type(self._type)

    def delete(self, name: str) -> bool:
        return self._store.delete(f"{self._type}:{name}")
