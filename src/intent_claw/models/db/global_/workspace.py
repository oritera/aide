"""Global database models for intent.db."""

from sqlmodel import Field, SQLModel

from intent_claw.store import register_global_table


@register_global_table
class WorkspaceRecord(SQLModel, table=True):
    __tablename__ = "workspaces"

    name: str = Field(primary_key=True)
    description: str = Field(default="")
    channels: str = Field(default="[]")
    bindings: str = Field(default="[]")
    project_root: str = Field(default="")
    executor: str = Field(default="")  # named executor from config.executors
    resources_json: str = Field(default="{}")
    template: str = Field(default="")
    sandbox_enabled: bool = Field(default=False)
    sandbox_image: str = Field(default="")
    enabled: bool = Field(default=False)
    created_at: str = Field(default="")
    updated_at: str = Field(default="")


@register_global_table
class ResourceRecord(SQLModel, table=True):
    __tablename__ = "resources"

    id: str = Field(primary_key=True)
    type: str = Field(default="")
    name: str = Field(default="")
    description: str = Field(default="")
    metadata_json: str = Field(default="{}")
    created_at: str = Field(default="")
    updated_at: str = Field(default="")
