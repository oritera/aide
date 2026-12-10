"""Global database models for intent.db."""

from sqlalchemy import JSON, Column
from sqlmodel import Field, SQLModel

from intent_claw.models.execution import ExecutorSpec
from intent_claw.store import register_global_table
from intent_claw.task.resource_refs import DEFAULT_EVALUATE_MODE


@register_global_table
class TaskRecord(SQLModel, table=True):
    """Task definition persisted in global intent.db."""

    __tablename__ = "tasks"  # type: ignore[assignment]

    id: str = Field(primary_key=True)
    name: str = Field(default="", index=True)
    workspace: str = Field(default="", index=True)
    description: str = ""
    task_dir: str = ""
    task_md: str = ""
    session_mode: str = Field(default="new")
    session_id_override: str = Field(default="")
    executor: str = ""
    pattern: str = Field(default="ralphloop")
    max_steps: int = Field(default=0)
    context_mode: str = Field(default="continuous")
    node_context: dict[str, list[str]] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    tools: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    default_evaluate_mode: str = Field(default=DEFAULT_EVALUATE_MODE)
    default_evaluate_resources: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSON, nullable=False),
    )
    node_evaluate_modes: dict[str, str] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    node_evaluate_resources: dict[str, list[str]] = Field(
        default_factory=dict,
        sa_column=Column(JSON, nullable=False),
    )
    publish_outbound: bool = True
    cron_expr: str = Field(default="")
    enabled: bool = Field(default=True)
    last_run_at: str | None = Field(default=None)
    run_count: int = Field(default=0)
    error_count: int = Field(default=0)
    last_error: str | None = Field(default=None)
    created_at: str = Field(default="")
    updated_at: str = Field(default="")

    @property
    def executor_spec(self) -> ExecutorSpec:
        """Typed executor selection derived from the compact storage value."""
        return ExecutorSpec.from_storage(self.executor)

    def to_execution_spec(self):
        from intent_claw.models.execution import PatternExecutionSpec

        has_default_evaluate_override = (
            self.default_evaluate_mode != DEFAULT_EVALUATE_MODE
            or bool(self.default_evaluate_resources)
        )
        return PatternExecutionSpec(
            pattern=self.pattern or "ralphloop",
            task_md=self.task_md,
            max_steps=self.max_steps,
            context_mode=self.context_mode,
            node_context=self.node_context,
            tools=list(self.tools),
            default_evaluate_mode=(
                self.default_evaluate_mode if has_default_evaluate_override else None
            ),
            default_evaluate_resources=(
                list(self.default_evaluate_resources)
                if has_default_evaluate_override and self.default_evaluate_resources
                else None
            ),
            node_evaluate_modes=self.node_evaluate_modes,
            node_evaluate_resources=self.node_evaluate_resources,
            task_id=self.id,
            task_name=self.name,
        )

    def to_info(self, routes=None):
        from intent_claw.models.task import TaskInfo
        return TaskInfo(
            id=self.id,
            name=self.name,
            workspace=self.workspace,
            description=self.description,
            task_dir=self.task_dir,
            task_md=self.task_md,
            session_mode=self.session_mode,
            session_id_override=self.session_id_override,
            executor=self.executor_spec,
            pattern=self.pattern,
            max_steps=self.max_steps,
            context_mode=self.context_mode,
            node_context=self.node_context,
            tools=list(self.tools),
            default_evaluate_mode=self.default_evaluate_mode,
            default_evaluate_resources=self.default_evaluate_resources,
            node_evaluate_modes=self.node_evaluate_modes,
            node_evaluate_resources=self.node_evaluate_resources,
            publish_outbound=self.publish_outbound,
            cron_expr=self.cron_expr,
            enabled=self.enabled,
            last_run_at=self.last_run_at,
            run_count=self.run_count,
            error_count=self.error_count,
            last_error=self.last_error,
            created_at=self.created_at,
            updated_at=self.updated_at,
            routes=routes or [],
        )
