"""Shared API response models."""

from __future__ import annotations

from pydantic import BaseModel, Field

from intent_claw.models.connector import EventResult
from intent_claw.models.types import JsonObject


class MutationResult(BaseModel):
    """Unified response for all create/update/delete/enable/disable mutations."""

    ok: bool
    id: str = ""
    detail: str = ""


class JobResultsResponse(BaseModel):
    results: list[EventResult]
    offset: int
    limit: int


class ChannelConfigResponse(BaseModel):
    name: str
    type: str = ""
    enabled: bool = True
    running: bool = False
    config: JsonObject = Field(default_factory=dict)


class ResourceContentResponse(BaseModel):
    name: str
    description: str = ""
    metadata: JsonObject = Field(default_factory=dict)
    content: str = ""
