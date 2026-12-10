"""HTTP-based skill registry (ClawHub-compatible)."""

from __future__ import annotations

import io
import logging
import zipfile
from pathlib import Path

import httpx
from pydantic import BaseModel, Field

from .base import RegistrySkillInfo, SkillRegistry

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 30.0  # seconds
_MAX_ZIP_SIZE = 50 * 1024 * 1024  # 50 MB


# ── ClawHub API response models ─────────────────────────────────


class ClawHubSearchItem(BaseModel):
    """Single item from /api/v1/search → results[]."""

    score: float = 0.0
    slug: str = ""
    displayName: str = ""
    summary: str = ""
    version: str | None = None

    def to_info(self) -> RegistrySkillInfo:
        return RegistrySkillInfo(
            slug=self.slug,
            name=self.displayName,
            description=self.summary,
            version=self.version or "",
            score=self.score,
            registry="http",
        )


class ClawHubSearchResponse(BaseModel):
    """Response from /api/v1/search."""

    results: list[ClawHubSearchItem] = Field(default_factory=list)


class ClawHubVersionInfo(BaseModel):
    """Nested version object in detail response."""

    version: str = ""


class ClawHubSkillDetail(BaseModel):
    """The ``skill`` object inside /api/v1/skills/{slug}."""

    slug: str = ""
    displayName: str = ""
    summary: str = ""
    tags: dict[str, str] = Field(default_factory=dict)


class ClawHubDetailResponse(BaseModel):
    """Response from /api/v1/skills/{slug}."""

    skill: ClawHubSkillDetail
    latestVersion: ClawHubVersionInfo | None = None

    def to_info(self) -> RegistrySkillInfo:
        version = ""
        if self.latestVersion:
            version = self.latestVersion.version
        if not version:
            version = self.skill.tags.get("latest", "")
        return RegistrySkillInfo(
            slug=self.skill.slug,
            name=self.skill.displayName,
            description=self.skill.summary,
            version=version,
            registry="http",
        )


# ── Registry implementation ──────────────────────────────────────


class HttpRegistry(SkillRegistry):
    """Fetch skills from an HTTP registry API (ClawHub-compatible)."""

    name = "http"

    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    async def search(self, query: str, limit: int = 10) -> list[RegistrySkillInfo]:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(
                f"{self._base_url}/api/v1/search",
                params={"q": query, "limit": limit},
                headers=self._headers(),
            )
            resp.raise_for_status()
            parsed = ClawHubSearchResponse.model_validate(resp.json())
            return [item.to_info() for item in parsed.results]

    async def get(self, slug: str) -> RegistrySkillInfo | None:
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(
                f"{self._base_url}/api/v1/skills/{slug}",
                headers=self._headers(),
            )
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            parsed = ClawHubDetailResponse.model_validate(resp.json())
            return parsed.to_info()

    async def download(
        self, slug: str, dest: Path, *, version: str | None = None
    ) -> bool:
        params: dict[str, str] = {"slug": slug}
        if version:
            params["version"] = version
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            resp = await client.get(
                f"{self._base_url}/api/v1/download",
                params=params,
                headers=self._headers(),
            )
            if resp.status_code != 200:
                logger.warning(
                    "Download failed for %s: HTTP %s", slug, resp.status_code
                )
                return False
            if len(resp.content) > _MAX_ZIP_SIZE:
                logger.warning(
                    "Download rejected for %s: %d bytes exceeds limit",
                    slug,
                    len(resp.content),
                )
                return False
            try:
                with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
                    zf.extractall(dest)
            except zipfile.BadZipFile:
                logger.warning("Download for %s is not a valid ZIP", slug)
                return False
            return True

    def _headers(self) -> dict[str, str]:
        h: dict[str, str] = {}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        return h
