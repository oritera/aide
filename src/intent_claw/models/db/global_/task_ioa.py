"""Internal IOA identity mapping for Aide tasks."""

from __future__ import annotations

from sqlmodel import Field, SQLModel

from intent_claw.store import register_global_table


@register_global_table
class TaskIOANodeRecord(SQLModel, table=True):
    """Internal mapping from an Aide task semantic identity to an IOA node."""

    __tablename__ = "task_ioa_nodes"  # type: ignore[assignment]

    workspace: str = Field(primary_key=True)
    task_id: str = Field(primary_key=True)
    ioa_node_id: str = Field(default="", index=True)
    ioa_token: str = Field(default="")
    node_name: str = Field(default="", index=True)
    created_at: str = Field(default="")
    updated_at: str = Field(default="")
