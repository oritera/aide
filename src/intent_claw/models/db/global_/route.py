"""Global database models for intent.db."""

from sqlalchemy import Column, String
from sqlmodel import Field, SQLModel

from intent_claw.store import register_global_table


@register_global_table
class RouteRule(SQLModel, table=True):
    """Routing rule: matches incoming requests to a task within a workspace."""

    __tablename__ = "route_rules"  # type: ignore[assignment]

    id: str = Field(primary_key=True)
    workspace: str = Field(default="", index=True)
    task_id: str = Field(default="", index=True)
    task_name: str = ""
    ingress_kind: str = Field(default="", sa_column=Column("source_type", String, default=""))
    source_name: str = Field(default="")
    exclusive: bool = False
    priority: int = Field(default=0)
    enabled: bool = Field(default=True)
    created_at: str = Field(default="")
