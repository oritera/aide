"""Shared runtime context models for intent_claw."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field, SkipValidation

from intent_config import AideConfig
from intent_claw.models.binding import BindingMeta
from intent_claw.models.execution import ExecutorSpec
from intent_claw.models.ioa_context import IOARequestContext
from intent_claw.models.types import JsonObject

if TYPE_CHECKING:
    from intent_config import ConfigManager
    from intent_core.executor.base import Executor
    from intent_core.runtime.event import EventBus
    from intent_claw.connector.manager import ConnectorManager
    from intent_claw.cron.scheduler import CronScheduler
    from intent_claw.ingress.channel_manager import ChannelManager
    from intent_claw.ingress.gateway import ExecutionGateway
    from intent_claw.ingress.store import ChannelStore
    from intent_claw.workspace.manager import WorkspaceManager
else:
    ConfigManager = object
    Executor = object
    EventBus = object
    ConnectorManager = object
    CronScheduler = object
    ChannelManager = object
    ExecutionGateway = object
    ChannelStore = object
    WorkspaceManager = object


class PlatformContext(BaseModel):
    """ConfigManager -> DB -> services -> WorkspaceManager full init result."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    config: AideConfig
    config_manager: SkipValidation[ConfigManager]
    executor: SkipValidation[Executor | None]
    event_bus: SkipValidation[EventBus]
    cron_scheduler: SkipValidation[CronScheduler]
    gateway: SkipValidation[ExecutionGateway]
    workspace_manager: SkipValidation[WorkspaceManager]


class BootstrapWorkspaceContext(BaseModel):
    """Complete runtime context for a single-workspace CLI operation."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    config: AideConfig
    workspace_manager: SkipValidation[WorkspaceManager]
    gateway: SkipValidation[ExecutionGateway]
    executor: SkipValidation[Executor | None]
    event_bus: SkipValidation[EventBus]
    cron_scheduler: SkipValidation[CronScheduler]
    workspace_name: str
    config_root: Path | None
    data_root: Path


class RequestContext(BaseModel):
    """Per-request context shared across the Claw agent loop."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    channel: str = ""
    session_id: str = ""
    task_id: str = ""
    trigger: str = ""
    resume_from_session: str = ""
    parent_session_id: str = ""
    resolved_task_session_id: str = ""
    ingress_session_id: str = ""
    workspace_name: str = ""
    task_name: str = ""
    task_pattern: str = ""
    metadata: JsonObject = Field(default_factory=dict)
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)
    publish_outbound: bool = False
    allow_delegation: bool = True
    binding: BindingMeta | None = None
    ioa: IOARequestContext = Field(default_factory=IOARequestContext)

    def event_context(self):
        """Return the event-layer representation for this request."""
        from intent_core.models.event import EventRequestContext

        return EventRequestContext(
            channel=self.channel,
            session_id=self.session_id,
            task_id=self.task_id,
            trigger=self.trigger,
            workspace_name=self.workspace_name,
            task_name=self.task_name,
            task_pattern=self.task_pattern,
            metadata=dict(self.metadata),
            publish_outbound=self.publish_outbound,
        )

    def bind_event(self, event: object):
        """Attach this request to an event and enrich outbound metadata."""
        from intent_core.models.event import BaseEvent, ClawOutboundEvent

        ctx = self.event_context()
        if isinstance(event, BaseEvent):
            event.bind_request_context(ctx)
        if isinstance(event, ClawOutboundEvent):
            meta = dict(event.metadata) if event.metadata else {}
            for key, val in self.metadata.items():
                if val and key not in meta:
                    meta[key] = val
            typed_values = {
                "task_id": self.task_id,
                "task_name": self.task_name,
                "task_pattern": self.task_pattern,
                "workspace_name": self.workspace_name,
                "trigger": self.trigger,
                "session_id": self.session_id,
            }
            for key, val in typed_values.items():
                if val:
                    meta[key] = val
            event.metadata = meta
        return ctx


class AppDependencies(BaseModel):
    """Typed dependency bundle stored on the FastAPI app state."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    workspace_manager: SkipValidation[WorkspaceManager]
    event_bus: SkipValidation[EventBus]
    cron_scheduler: SkipValidation[CronScheduler]
    channel_manager: SkipValidation[ChannelManager]
    gateway: SkipValidation[ExecutionGateway | None] = None
    channel_store: SkipValidation[ChannelStore | None] = None
    connector_manager: SkipValidation[ConnectorManager | None] = None
