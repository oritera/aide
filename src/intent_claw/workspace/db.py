"""Workspace database models for workspace.db."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from sqlmodel import Field, SQLModel

from intent_claw.store import register_workspace_table

if TYPE_CHECKING:
    from intent_claw.models.checkpoint import Checkpoint


@register_workspace_table
class SessionRecord(SQLModel, table=True):
    __tablename__ = "sessions"
    session_id: str = Field(primary_key=True)
    channel: str = Field(default="")
    task_id: str | None = Field(default=None, index=True)
    source: str = Field(default="chat")
    status: str = Field(default="active")  # SessionStatus values
    result: str = Field(default="")
    error: str | None = Field(default=None)
    created_at: str = Field(default="")
    updated_at: str = Field(default="", index=True)
    checkpoints_json: str = Field(default="[]")

    def get_checkpoints(self) -> list[Checkpoint]:
        """Parse and validate checkpoints from JSON storage."""
        from intent_claw.models.checkpoint import Checkpoint

        return [Checkpoint.model_validate(item) for item in self._parse_checkpoints_json()]

    def set_checkpoints(self, checkpoints: "list[Checkpoint]") -> None:
        """Serialize typed checkpoints back to JSON for storage."""
        self.checkpoints_json = json.dumps(
            [cp.model_dump(mode="json") for cp in checkpoints],
            ensure_ascii=False,
        )

    def _parse_checkpoints_json(self) -> list[dict]:
        try:
            raw = json.loads(self.checkpoints_json or "[]")
        except Exception:
            return []
        if not isinstance(raw, list):
            return []
        return [item for item in raw if isinstance(item, dict)]
