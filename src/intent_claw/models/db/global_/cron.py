"""Global database models for intent.db."""

from sqlmodel import Field, SQLModel

from intent_claw.store import register_global_table


@register_global_table
class CronJob(SQLModel, table=True):
    id: str = Field(primary_key=True)
    workspace: str = Field(default="", index=True)
    cron_expr: str
    prompt: str
    name: str = ""
    trigger_type: str
    task_id: str = Field(default="")
    created_at: str = ""
