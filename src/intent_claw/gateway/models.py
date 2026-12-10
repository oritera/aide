"""Gateway-specific request/payload models (pure HTTP DTOs)."""

from pydantic import BaseModel, ConfigDict, Field

from intent_core.models.checkpoint import Checkpoint
from intent_claw.models.execution import ExecutorSpec
from intent_claw.models.types import JsonObject


class TriggerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str
    channel: str = "api"
    session_id: str = ""
    publish_outbound: bool = False
    task_id: str = ""
    skills: list[str] = Field(default_factory=list)
    executor: ExecutorSpec = Field(default_factory=ExecutorSpec)
    metadata: JsonObject = Field(default_factory=dict)
    resume_session: str | None = None
    checkpoint_resume: Checkpoint | None = None


class CronJobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cron_expr: str
    prompt: str
    name: str | None = None


class ResourceBody(BaseModel):
    """Generic resource body — patterns, connectors."""

    model_config = ConfigDict(extra="forbid")

    content: str
    description: str = ""


class SkillBody(ResourceBody):
    """Skill body — inherits ResourceBody, adds skill-specific fields."""

    always: bool = False
    requirements: list[str] = Field(default_factory=list)

class MtpToolRecord(BaseModel):
    model_config = ConfigDict(extra="ignore")

    namespace: str
    namespace_description: str = ""
    toolset: str
    toolset_description: str = ""
    name: str
    qualified_name: str = ""
    description: str = ""
    signature: str = ""
    type: str = ""
    enabled: bool = False
    runtime_active: bool | None = None
    available: bool = True
    builtin: bool = False


class MtpToolsResponse(BaseModel):
    active_tools: list[MtpToolRecord] = Field(default_factory=list)
    available_tools: list[MtpToolRecord] = Field(default_factory=list)
    enabled_toolsets: list[str] = Field(default_factory=list)
