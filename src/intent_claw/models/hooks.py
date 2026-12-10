"""Hook system models — HookEntry and re-exports from intent_core."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, Field, ConfigDict

from intent_core.models.hooks import (
    MODIFYING_EVENTS,
    HookAction,
    HookEvent,
    HookResult,
)


class HookEntry(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    events: list[HookEvent]
    func: Callable[..., object] | None = Field(default=None, exclude=True)


__all__ = [
    "MODIFYING_EVENTS",
    "HookAction",
    "HookEntry",
    "HookEvent",
    "HookResult",
]
