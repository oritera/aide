from __future__ import annotations

from pathlib import Path

from intent_claw.task.resource_refs import (
    TaskEvaluateConfig,
    canonical_task_resource_ref,
    normalize_task_resource_list,
    resolve_task_resource_blocks,
)


def _write_skill(config_root: Path, name: str, content: str) -> None:
    skill_dir = config_root / "skills" / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name}\n---\n{content}\n",
        encoding="utf-8",
    )


def test_normalize_task_resource_list_deduplicates_prompt_refs() -> None:
    assert normalize_task_resource_list(["triage", "prompt:triage", "skill:review"]) == [
        "triage",
        "skill:review",
    ]
    assert canonical_task_resource_ref("triage") == "prompt:triage"


def test_build_applies_business_rules() -> None:
    """build() applies business rules: infer mode from resources, drop resources for hitl."""
    config = TaskEvaluateConfig.build(
        default_evaluate_mode="autoapprove",
        default_evaluate_resources=["quality", "skill:reviewer"],
        node_evaluate_modes={
            "plan": "autoapprove",
            "review": "hitl",
        },
        node_evaluate_resources={
            "plan": ["prompt:quality", "skill:reviewer"],
            "review": ["ignored-because-hitl"],
            "execute": ["inline criteria"],
        },
    )

    assert config.default_evaluate_mode == "autoapprove"
    assert config.default_evaluate_resources == ["quality", "skill:reviewer"]
    assert config.node_evaluate_modes == {
        "plan": "autoapprove",
        "review": "hitl",
        "execute": "autoapprove",
    }
    assert config.node_evaluate_resources == {
        "plan": ["prompt:quality", "skill:reviewer"],
        "execute": ["inline criteria"],
    }


def test_build_drops_default_resources_for_hitl() -> None:
    config = TaskEvaluateConfig.build(
        default_evaluate_mode="hitl",
        default_evaluate_resources=["prompt:quality"],
        node_evaluate_modes={"review": "hitl"},
        node_evaluate_resources={"review": ["still ignored"]},
    )

    assert config.default_evaluate_mode == "hitl"
    assert config.default_evaluate_resources == []
    assert config.node_evaluate_modes == {"review": "hitl"}
    assert config.node_evaluate_resources == {}


def test_resolve_task_resource_blocks_supports_prompt_and_skill(tmp_path: Path) -> None:
    config_root = tmp_path / ".aide"
    prompts_dir = config_root / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (prompts_dir / "triage.md").write_text("Prompt body", encoding="utf-8")
    _write_skill(config_root, "reviewer", "Skill body")

    blocks = resolve_task_resource_blocks(
        ["prompt:triage", "skill:reviewer"],
        config_root=config_root,
    )

    assert blocks == [
        ("Prompt Resource: triage", "Prompt body"),
        ("Skill Resource: reviewer", "Skill body"),
    ]


def test_effective_criteria_supports_refs_and_inline(tmp_path: Path) -> None:
    config_root = tmp_path / ".aide"
    prompts_dir = config_root / "prompts"
    prompts_dir.mkdir(parents=True, exist_ok=True)
    (prompts_dir / "quality.md").write_text("Check completeness", encoding="utf-8")
    _write_skill(config_root, "security", "Check security impact")

    config = TaskEvaluateConfig.build(
        default_evaluate_mode="autoapprove",
        default_evaluate_resources=["prompt:quality"],
        node_evaluate_modes={
            "plan": "autoapprove",
            "review": "autoapprove",
            "execute": "autoapprove",
            "manual-node": "hitl",
        },
        node_evaluate_resources={
            "plan": ["prompt:quality", "skill:security"],
            "review": ["Steps are clear and actionable"],
        },
    )
    resolved = config.effective_criteria(
        ["plan", "review", "execute", "manual-node"],
        config_root=config_root,
    )

    assert "[Prompt Resource: quality]\nCheck completeness" in resolved["plan"]
    assert "[Skill Resource: security]\nCheck security impact" in resolved["plan"]
    assert resolved["review"] == "[Inline Criteria]\nSteps are clear and actionable"
    assert "execute" not in resolved
    assert "manual-node" not in resolved


def test_effective_criteria_does_not_treat_missing_prompt_name_as_inline() -> None:
    config = TaskEvaluateConfig.build(
        default_evaluate_mode="autoapprove",
        node_evaluate_modes={"plan": "autoapprove"},
        node_evaluate_resources={"plan": ["triage"]},
    )
    resolved = config.effective_criteria(["plan"])

    assert resolved == {}

