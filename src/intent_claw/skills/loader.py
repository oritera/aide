"""Skills loader — discovers workspace + user global + builtin resource skills.

Discovery order (later overrides earlier):
1. Builtin (package resources/skills/) — read-only, shipped with aide
2. User global (~/.aide/resources/skills/) — user-installed globally
3. Workspace ({workspace}/.aide/skills/) — workspace-specific
"""

from __future__ import annotations

from pathlib import Path

from intent_core.runtime.skills import (
    Skill,
    SkillsLoader as _CoreSkillsLoader,
    _parse_frontmatter,
    _parse_requires,
    _scan_files,
    _strip_frontmatter,
    check_requirements,
)

from intent_claw.paths import builtin_resource_dir
from intent_claw.paths import RESOURCES_DIR


class SkillsLoader(_CoreSkillsLoader):
    """Discover skills from three layers, with workspace overriding everything:

    1. Builtin: package builtin from aide/resources/skills/
    2. User global: ~/.aide/resources/skills/ (user-added)
    3. Workspace: {workspace}/.aide/skills/ (workspace-specific)

    Later discovery steps override earlier ones if same name exists.
    """

    def __init__(self, workspace: Path) -> None:
        super().__init__(workspace)
        self._default_skills_dir = builtin_resource_dir("skills")
        # Get user global skills directory from ~/.aide/resources/skills
        from intent_config import ConfigManager
        cm = ConfigManager()
        user_data_root = Path(cm.config.claw.data_root).expanduser()
        self._user_global_skills_dir = user_data_root / "resources" / "skills"

    def discover(self) -> None:
        super().discover()
        # Load builtin first
        if not self._default_skills_dir.exists():
            return
        for d in sorted(self._default_skills_dir.iterdir()):
            if not d.is_dir():
                continue
            skill_file = d / "SKILL.md"
            if not skill_file.exists():
                continue
            # Workspace skills take precedence over defaults
            if d.name in self.skills:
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
        # Then load user global skills (user global overrides builtin)
        if not self._user_global_skills_dir.exists():
            return
        for d in sorted(self._user_global_skills_dir.iterdir()):
            if not d.is_dir():
                continue
            skill_file = d / "SKILL.md"
            if not skill_file.exists():
                continue
            # Workspace skills take precedence over user global
            if d.name in self.skills:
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

    def get(self, name: str) -> Skill | None:
        return self.skills.get(name)

    def items(self) -> dict[str, Skill]:
        return self.skills


__all__ = ["Skill", "SkillsLoader"]
