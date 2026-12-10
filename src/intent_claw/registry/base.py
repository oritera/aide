"""Skill registry abstraction."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from pydantic import BaseModel, Field


class RegistrySkillInfo(BaseModel):
    """Metadata for a skill in the registry."""

    slug: str
    name: str
    description: str = ""
    version: str = ""
    author: str = ""
    tags: list[str] = Field(default_factory=list)
    score: float = 0.0
    registry: str = ""


class SkillRegistry(ABC):
    """Abstract base for skill registries."""

    name: str = "base"

    @abstractmethod
    async def search(self, query: str, limit: int = 10) -> list[RegistrySkillInfo]: ...

    @abstractmethod
    async def get(self, slug: str) -> RegistrySkillInfo | None: ...

    @abstractmethod
    async def download(self, slug: str, dest: Path, *, version: str | None = None) -> bool:
        """Download and extract skill to dest directory. Returns True on success."""
        ...
