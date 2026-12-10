"""Skill prompt injection helpers.

Generates skill summary text for injection into system/user prompts.
Progressive discovery uses MTP builtin tools (read, glob) — no
dedicated skill tools needed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from intent_core.runtime.skills import SkillResolver


def build_skill_context(resolver: SkillResolver, names: list[str]) -> str:
    """Build a prompt-injectable skill summary.

    Returns a text block describing available skills with their
    directories and sub-files.  The agent uses ``read()`` / ``glob()``
    builtins for progressive discovery of skill content.

    Returns empty string when no skills match.
    """
    items = resolver.list_skills(names)
    if not items:
        return ""
    lines: list[str] = []
    for item in items:
        status = "available" if item["available"] else "unavailable"
        line = f"- {item['name']}: {item['description']} [{status}]"
        line += f"\n  dir: {item['dir']}"
        files = item.get("files", [])
        if files:
            line += f"\n  files: {', '.join(files)}"
        if not item["available"] and item.get("missing"):
            line += f"\n  missing: {', '.join(item['missing'])}"
        lines.append(line)
    return (
        "Skills are prompt assets, not `/run` targets.\n"
        "Use read(\"<dir>/SKILL.md\") to load a skill's full content.\n"
        "Use glob(\"*\", root=\"<dir>\") to browse a skill directory.\n"
        "Use read(\"<dir>/<file>\") to read a sub-file.\n\n"
        + "\n".join(lines)
    )
