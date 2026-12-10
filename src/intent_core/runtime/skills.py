"""Skill discovery, loading, and tool-based access for prompt injection."""

from __future__ import annotations

import logging
import os
import re
import shutil
from pathlib import Path
from typing import cast

import yaml

log = logging.getLogger(__name__)
from pydantic import BaseModel, Field
from intent_core.models.types import RuntimeMap


# ── Models ─────────────────────────────────────────────────────────

class SkillRequires(BaseModel):
    bins: list[str] = Field(default_factory=list)
    env: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)


class SkillEligibility(BaseModel):
    available: bool = True
    missing_bins: list[str] = Field(default_factory=list)
    missing_env: list[str] = Field(default_factory=list)


class Skill(BaseModel):
    """Single workspace skill parsed from SKILL.md."""

    name: str
    description: str = ""
    path: Path
    content: str = ""
    always: bool = False
    requirements: list[str] = Field(default_factory=list)
    requires: SkillRequires = Field(default_factory=SkillRequires)
    files: list[str] = Field(default_factory=list)
    eligibility: SkillEligibility = Field(default_factory=SkillEligibility)


# ── Frontmatter helpers ──────────────────────────────────────────────

from intent_core.utils.markdown import parse_frontmatter as _parse_frontmatter
from intent_core.utils.markdown import strip_frontmatter as _strip_frontmatter


# ── Requirement helpers ──────────────────────────────────────────────

def _parse_requires(fm: RuntimeMap) -> SkillRequires:
    """Parse requires field, compatible with old list format and new dict format."""
    req = fm.get("requires", {})
    if isinstance(req, list):
        return SkillRequires(bins=req)
    if isinstance(req, dict):
        return SkillRequires(
            bins=req.get("bins", []),
            env=req.get("env", []),
            tools=req.get("tools", []),
        )
    return SkillRequires()


def check_requirements(reqs: SkillRequires) -> SkillEligibility:
    missing_bins = [b for b in reqs.bins if shutil.which(b) is None]
    missing_env = [e for e in reqs.env if not os.environ.get(e)]
    return SkillEligibility(
        available=not missing_bins and not missing_env,
        missing_bins=missing_bins,
        missing_env=missing_env,
    )


# ── Directory scanner ────────────────────────────────────────────────

def _scan_files(skill_dir: Path, limit: int = 50) -> list[str]:
    """Scan skill directory, return relative paths of files other than SKILL.md."""
    files: list[str] = []
    for p in sorted(skill_dir.rglob("*")):
        if p.is_file() and p.name != "SKILL.md":
            files.append(p.relative_to(skill_dir).as_posix())
            if len(files) >= limit:
                break
    return files


# ── SkillsLoader (full discovery, used by intent_claw) ───────────────

class SkillsLoader:
    """Discover and load all SKILL.md files from workspace/skills/."""

    def __init__(self, workspace: Path) -> None:
        self.workspace: Path = workspace
        self.skills_dir: Path = workspace / "skills"
        self.skills: dict[str, Skill] = {}

    def discover(self) -> None:
        self.skills.clear()
        if not self.skills_dir.exists():
            return
        for d in self.skills_dir.iterdir():
            if not d.is_dir():
                continue
            skill_file = d / "SKILL.md"
            if not skill_file.exists():
                continue
            raw = skill_file.read_text(encoding="utf-8")
            meta = _parse_frontmatter(raw)
            requires = _parse_requires(meta)
            self.skills[d.name] = Skill(
                name=meta.get("name", d.name),
                description=meta.get("description", ""),
                path=skill_file,
                content=_strip_frontmatter(raw),
                always=meta.get("always", False),
                requirements=meta.get("requirements", []),
                requires=requires,
                files=_scan_files(d),
                eligibility=check_requirements(requires),
            )

    def get_always_skills(self) -> list[Skill]:
        return [s for s in self.skills.values() if s.always]

    def get_skill_content(self, name: str) -> str | None:
        s = self.skills.get(name)
        return s.content if s else None


# ── SkillResolver (on-demand by name, used by prompt tooling) ─────────

class SkillResolver:
    """Resolve skills by name and provide tool-based access.

    Accepts an optional *loader* (``SkillsLoader``) to reuse already-parsed
    skill data instead of re-reading from disk.  When a loader is provided
    and the skill is found in ``loader.skills``, parsing is skipped entirely.
    Falls back to on-demand disk parsing for names not in the loader.
    """

    def __init__(
        self, workspace: Path, *, loader: SkillsLoader | None = None
    ) -> None:
        self._workspace: Path = workspace
        self._skills_dir: Path = workspace / "skills"
        self._loader = loader
        self._cache: dict[str, RuntimeMap | None] = {}

    @staticmethod
    def _skill_to_entry(skill: Skill) -> RuntimeMap:
        """Convert an already-parsed Skill to a resolver cache entry."""
        return {
            "name": skill.name,
            "description": skill.description,
            "always": skill.always,
            "content": skill.content,
            "path": str(skill.path.resolve()),
            "dir": str(skill.path.parent.resolve()),
            "files": skill.files,
            "requires": None,
            "eligibility": skill.eligibility,
        }

    def _load(self, name: str) -> RuntimeMap | None:
        if name in self._cache:
            return self._cache[name]
        # Prefer loader data (already parsed, avoids re-reading disk)
        if self._loader and name in self._loader.skills:
            entry = self._skill_to_entry(self._loader.skills[name])
            self._cache[name] = entry
            return entry
        # Fallback: parse from disk
        skill_dir = self._skills_dir / name
        skill_file = skill_dir / "SKILL.md"
        if not skill_file.exists():
            self._cache[name] = None
            return None
        raw = skill_file.read_text(encoding="utf-8")
        fm = _parse_frontmatter(raw)
        requires = _parse_requires(fm)
        entry: RuntimeMap = {
            "name": fm.get("name", name),
            "description": fm.get("description", ""),
            "always": fm.get("always", False),
            "content": _strip_frontmatter(raw),
            "path": str(skill_file.resolve()),
            "dir": str(skill_dir.resolve()),
            "files": _scan_files(skill_dir),
            "requires": requires,
            "eligibility": check_requirements(requires),
        }
        self._cache[name] = entry
        return entry

    # ── Public accessors (used by skill tools) ────────────────────

    def list_skills(self, names: list[str]) -> list[RuntimeMap]:
        """Return summary list for the given skill names."""
        result: list[RuntimeMap] = []
        for name in names:
            meta = self._load(name)
            if meta is None:
                continue
            elig = cast(SkillEligibility, meta["eligibility"])
            result.append({
                "name": meta["name"],
                "description": meta["description"],
                "available": elig.available,
                "missing": elig.missing_bins + elig.missing_env,
                "dir": meta["dir"],
                "files": meta.get("files", []),
            })
        return result

    def get_skill_content(self, name: str) -> str | None:
        """Return full SKILL.md content (frontmatter stripped)."""
        meta = self._load(name)
        return meta["content"] if meta else None

    def get_skill_files(self, name: str) -> list[str] | None:
        """Return list of sub-files in the skill directory."""
        meta = self._load(name)
        return meta.get("files") if meta else None

    def read_skill_file(self, name: str, rel_path: str) -> str | None:
        """Read a sub-file from the skill directory (with path traversal guard + 32KB truncation)."""
        meta = self._load(name)
        if meta is None:
            return None
        skill_dir = Path(meta["dir"])
        target = (skill_dir / rel_path).resolve()
        if not target.is_relative_to(skill_dir.resolve()):
            return "Error: path escapes skill directory"
        if not target.is_file():
            return f"File not found: {rel_path}"
        content = target.read_text(encoding="utf-8")
        if len(content) > 32 * 1024:
            content = content[:32 * 1024] + "\n... (truncated at 32KB)"
        return content
