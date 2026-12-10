"""Global database models for intent.db."""

from enum import StrEnum

from sqlmodel import Field, SQLModel

from intent_claw.store import register_global_table


class CursorStatus(StrEnum):
    SUCCESS = "success"
    ERROR = "error"


@register_global_table
class ConnectorJobRecord(SQLModel, table=True):
    __tablename__ = "connector_jobs"

    id: str = Field(primary_key=True)
    workspace: str = Field(default="", index=True)
    connector_name: str = Field(index=True)
    status: str
    trigger: str
    total_events: int = 0
    completed_events: int = 0
    failed_events: int = 0
    created_at: str = ""
    started_at: str | None = None
    completed_at: str | None = None
    error: str | None = None

    def to_info(self):
        from intent_claw.models.connector import JobInfo
        return JobInfo(
            id=self.id,
            connector_name=self.connector_name,
            status=self.status,
            trigger=self.trigger,
            total_events=self.total_events,
            completed_events=self.completed_events,
            failed_events=self.failed_events,
            created_at=self.created_at,
            started_at=self.started_at,
            completed_at=self.completed_at,
            error=self.error,
        )


@register_global_table
class ConnectorCursorRecord(SQLModel, table=True):
    """Tracks the last-processed state of each connector event for dedup."""

    __tablename__ = "connector_cursors"

    id: str = Field(primary_key=True)
    connector_name: str = Field(index=True)
    workspace: str = ""
    event_key: str = ""
    updated_at: str = ""
    processed_at: str = ""
    status: str = CursorStatus.SUCCESS
