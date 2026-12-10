"""Coordinates multiple skill registries."""

import asyncio
import json
import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from .base import RegistrySkillInfo, SkillRegistry

if TYPE_CHECKING:
    from intent_config import AideConfig

logger = logging.getLogger(__name__)

_ORIGIN_FILE = ".skill-origin.json"
_DEFAULT_CLAWHUB_URL = "https://clawhub.ai"


def _registry_cache_dir(config: "AideConfig") -> Path:
    return Path(config.claw.data_root).expanduser() / "registry-cache"


def _read_origin(skill_dir: Path) -> dict | None:
    origin = skill_dir / _ORIGIN_FILE
    if not origin.exists():
        return None
    try:
        return json.loads(origin.read_text("utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        logger.debug("Failed to read origin file %s: %s", origin, e)
        return None


class RegistryManager:
    """Fan-out search and install across multiple registries."""

    def __init__(self) -> None:
        self._registries: list[SkillRegistry] = []

    @property
    def has_registries(self) -> bool:
        return bool(self._registries)

    def add(self, registry: SkillRegistry) -> None:
        self._registries.append(registry)

    @classmethod
    def from_config(
        cls,
        config: "AideConfig | None" = None,
        *,
        include_default_clawhub: bool = False,
    ) -> "RegistryManager | None":
        from intent_config import ConfigManager

        active = config if config is not None else ConfigManager().config
        registry = active.claw.registry
        manager = cls()

        hub_url = registry.clawhub_url if registry.clawhub_url else (_DEFAULT_CLAWHUB_URL if include_default_clawhub else "")
        if hub_url:
            from .http_registry import HttpRegistry

            manager.add(HttpRegistry(hub_url, token=registry.clawhub_token or None))

        if registry.git_repo:
            from .git_registry import GitRegistry

            manager.add(GitRegistry(registry.git_repo, _registry_cache_dir(active)))

        return manager if manager.has_registries else None

    async def search(self, query: str, limit: int = 10) -> list[RegistrySkillInfo]:
        """Fan-out search across all registries, merge by score."""
        tasks = [r.search(query, limit) for r in self._registries]
        results_list = await asyncio.gather(*tasks, return_exceptions=True)
        merged: list[RegistrySkillInfo] = []
        for results in results_list:
            if isinstance(results, list):
                merged.extend(results)
        merged.sort(key=lambda x: x.score, reverse=True)
        return merged[:limit]

    async def install(self, slug: str, workspace_path: Path) -> str:
        """Download skill from first registry that has it, install to workspace."""
        dest = workspace_path / "skills" / slug
        for reg in self._registries:
            info = await reg.get(slug)
            if info is None:
                continue
            dest.mkdir(parents=True, exist_ok=True)
            ok = await reg.download(slug, dest, version=info.version or None)
            if ok:
                (dest / _ORIGIN_FILE).write_text(
                    json.dumps({
                        "registry": reg.name,
                        "slug": slug,
                        "version": info.version,
                    }),
                    "utf-8",
                )
                return f"Installed '{slug}' v{info.version} from {reg.name} registry"
        return f"Skill '{slug}' not found in any registry"

    async def update(self, slug: str, workspace_path: Path) -> str:
        """Update an installed skill if a newer version is available."""
        skill_dir = workspace_path / "skills" / slug
        origin = _read_origin(skill_dir)
        if origin is None:
            return f"Skill '{slug}' has no origin metadata — cannot update"

        for reg in self._registries:
            info = await reg.get(slug)
            if info is None:
                continue
            if info.version and info.version == origin.get("version"):
                return f"Skill '{slug}' is already up-to-date (v{info.version})"
            # Re-download into a temp dir then swap
            tmp = skill_dir.parent / f".{slug}.updating"
            tmp.mkdir(parents=True, exist_ok=True)
            try:
                ok = await reg.download(slug, tmp, version=info.version or None)
                if not ok:
                    continue
                # Preserve origin file, replace content
                for item in skill_dir.iterdir():
                    if item.name == _ORIGIN_FILE:
                        continue
                    if item.is_dir():
                        shutil.rmtree(item)
                    else:
                        item.unlink()
                for item in tmp.iterdir():
                    shutil.move(str(item), str(skill_dir / item.name))
                (skill_dir / _ORIGIN_FILE).write_text(
                    json.dumps({
                        "registry": reg.name,
                        "slug": slug,
                        "version": info.version,
                    }),
                    "utf-8",
                )
                old_ver = origin.get("version", "?")
                return f"Updated '{slug}' from v{old_ver} to v{info.version}"
            finally:
                if tmp.exists():
                    shutil.rmtree(tmp, ignore_errors=True)
        return f"Skill '{slug}' not found in any registry"

    async def update_all(self, workspace_path: Path) -> list[str]:
        """Update all installed skills that have origin metadata."""
        skills_dir = workspace_path / "skills"
        if not skills_dir.exists():
            return ["No skills directory found"]
        results: list[str] = []
        for skill_dir in sorted(skills_dir.iterdir()):
            if not skill_dir.is_dir():
                continue
            origin = _read_origin(skill_dir)
            if origin is None:
                continue
            msg = await self.update(origin.get("slug", skill_dir.name), workspace_path)
            results.append(msg)
        return results or ["No installed skills with origin metadata found"]
