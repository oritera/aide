"""Channel/connector source models."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChannelBinding(BaseModel):
    """Workspace-side declaration: which channel + session this workspace listens to."""

    channel: str
    session_id: str = ""


class SourceConfig(BaseModel):
    """Configuration base class shared by Channel and Connector configs."""

    name: str
    description: str = ""
    enabled: bool = True
    allow_from: list[str] = Field(default_factory=list)


# Backward-compat aliases
IngressBinding = ChannelBinding
IngressConfig = SourceConfig
