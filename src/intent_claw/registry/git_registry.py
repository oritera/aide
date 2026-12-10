"""Git-based skill registry — clone/pull a git repo as skill source."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import logging

import yaml

from .base import RegistrySkillInfo, SkillRegistry

log = logging.getLogger(__name__)


class GitRegistry(SkillRegistry):
    """Use a git repository as a skill registry."""

    name = "git"

    def __init__(self, repo_url: str, local_path: Path) -> None:
        self._repo_url = repo_url
        self._local_path = local_path

    async def search(self, query: str, limit: int = 10) -> list[RegistrySkillInfo]:
        self._ensure_cloned()
        results: list[RegistrySkillInfo] = []
        skills_dir = self._local_path / "skills"
        if not skills_dir.exists():
            return []
        for skill_dir in skills_dir.iterdir():
            if skill_dir.is_dir() and query.lower() in skill_dir.name.lower():
                meta = self._read_meta(skill_dir)
                results.append(meta)
        return sorted(results, key=lambda x: x.score, reverse=True)[:limit]

    async def get(self, slug: str) -> RegistrySkillInfo | None:
        self._ensure_cloned()
        skill_dir = self._local_path / "skills" / slug
        if not skill_dir.exists():
            return None
        return self._read_meta(skill_dir)

    async def download(self, slug: str, dest: Path, *, version: str | None = None) -> bool:
        self._ensure_cloned()
        src = self._local_path / "skills" / slug
        if not src.exists():
            return False
        shutil.copytree(src, dest, dirs_exist_ok=True)
        return True

    def _ensure_cloned(self) -> None:
        if not self._local_path.exists():
            subprocess.run(
                ["git", "clone", "--depth=1", self._repo_url, str(self._local_path)],
                check=True,
                capture_output=True,
            )

    def _read_meta(self, skill_dir: Path) -> RegistrySkillInfo:
        """Read skill metadata from SKILL.md frontmatter or skill.yaml."""
        meta: dict = {"slug": skill_dir.name, "name": skill_dir.name, "registry": self.name}
        # Try skill.yaml first
        yaml_path = skill_dir / "skill.yaml"
        if yaml_path.exists():
            try:
                data = yaml.safe_load(yaml_path.read_text("utf-8")) or {}
                meta.update({
                    "description": data.get("description", ""),
                    "version": data.get("version", ""),
                    "author": data.get("author", ""),
                    "tags": data.get("tags", []),
                })
            except (yaml.YAMLError, OSError) as e:
                log.debug("Failed to read skill.yaml in %s: %s", skill_dir.name, e)
        # Try SKILL.md frontmatter
        skill_md = skill_dir / "SKILL.md"
        if skill_md.exists():
            try:
                text = skill_md.read_text("utf-8")
                if text.startswith("---"):
                    end = text.index("---", 3)
                    fm = yaml.safe_load(text[3:end]) or {}
                    meta.setdefault("description", fm.get("description", ""))
                    meta.setdefault("version", fm.get("version", ""))
                    meta.setdefault("author", fm.get("author", ""))
            except (yaml.YAMLError, ValueError, OSError) as e:
                log.debug("Failed to read SKILL.md frontmatter in %s: %s", skill_dir.name, e)
        return RegistrySkillInfo(**{k: v for k, v in meta.items() if k in RegistrySkillInfo.model_fields})
