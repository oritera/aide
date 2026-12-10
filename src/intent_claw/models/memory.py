"""Memory models."""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel


class MemoryCategory(str, Enum):
    CORE = "core"
    DAILY = "daily"


class MemoryEntry(BaseModel):
    id: str
    key: str
    content: str
    category: MemoryCategory
    timestamp: str
    session_id: str | None = None
    score: float | None = None
