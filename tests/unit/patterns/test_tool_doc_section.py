from __future__ import annotations

from pathlib import Path

import pytest

from intent_core.prompting import PromptCompileContext
from intent_claw.agent.sections import SkillListingSection, SkillProtocolSection
from intent_claw.skills.loader import SkillsLoader


def _write_skill(root: Path, name: str, content: str) -> None:
    skill_dir = root / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")


@pytest.mark.asyncio
async def test_skill_protocol_section_renders_skill_usage_contract(tmp_path: Path) -> None:
    config_root = tmp_path / ".aide"
    _write_skill(
        config_root,
        "local-guide",
        "---\nname: local-guide\ndescription: Local guide\nalways: true\n---\nLocal body.",
    )
    loader = SkillsLoader(config_root)
    loader.discover()

    text = await SkillProtocolSection().build(
        PromptCompileContext(
            mode="system",
            workspace=config_root,
            config_root=config_root,
            skills=loader,
        )
    )

    assert "Skills are reusable workspace prompt assets." in text
    assert "read_skill(name)" in text
    assert "submit_checkpoint" not in text


@pytest.mark.asyncio
async def test_skill_listing_only_includes_workspace_scoped_skills(
    tmp_path: Path,
) -> None:
    config_root = tmp_path / ".aide"
    builtin_root = tmp_path / "builtin"
    user_root = tmp_path / "user"

    _write_skill(
        config_root,
        "local-guide",
        "---\nname: local-guide\ndescription: Local guide\nalways: true\n---\nLocal body.",
    )
    _write_skill(
        builtin_root,
        "ctf-ops",
        "---\nname: ctf-ops\ndescription: Builtin CTF\nalways: true\n---\nBuiltin body.",
    )

    loader = SkillsLoader(config_root)
    loader._default_skills_dir = builtin_root / "skills"
    loader._user_global_skills_dir = user_root / "skills"
    loader.discover()

    text = await SkillListingSection().build(
        PromptCompileContext(
            mode="system",
            workspace=config_root,
            config_root=config_root,
            skills=loader,
        ),
    )

    assert "local-guide" in text
    assert "Local guide" in text
    assert "ctf-ops" not in text
    assert "Builtin CTF" not in text


@pytest.mark.asyncio
async def test_skill_listing_includes_selected_builtin_skill(
    tmp_path: Path,
) -> None:
    config_root = tmp_path / ".aide"
    builtin_root = tmp_path / "builtin"
    user_root = tmp_path / "user"

    _write_skill(
        config_root,
        "local-guide",
        "---\nname: local-guide\ndescription: Local guide\nalways: true\n---\nLocal body.",
    )
    _write_skill(
        builtin_root,
        "team",
        "---\nname: team\ndescription: Team protocol\n---\nTeam body.",
    )

    loader = SkillsLoader(config_root)
    loader._default_skills_dir = builtin_root / "skills"
    loader._user_global_skills_dir = user_root / "skills"
    loader.discover()

    text = await SkillListingSection().build(
        PromptCompileContext(
            mode="system",
            workspace=config_root,
            config_root=config_root,
            skills=loader,
            task_skills=["team"],
        ),
    )

    assert "team" in text
    assert "Team protocol" in text
    assert "local-guide" not in text
