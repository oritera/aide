from __future__ import annotations

from pathlib import Path

from intent_claw.agent.resources import managed_prompt_names, resolve_prompt_path
from intent_claw.paths import RESOURCES_DIR


def test_all_root_prompt_files_are_resolvable() -> None:
    prompt_dir = RESOURCES_DIR / "prompts"
    paths_on_disk = sorted(prompt_dir.glob("*.md"))

    assert paths_on_disk
    assert [resolve_prompt_path(path.stem) for path in paths_on_disk] == paths_on_disk


def test_managed_prompt_names_are_backed_by_builtin_assets() -> None:
    prompt_dir = RESOURCES_DIR / "prompts"
    assert managed_prompt_names()
    assert all((prompt_dir / f"{name}.md").is_file() for name in managed_prompt_names())
