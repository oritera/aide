"""Task prompt/evaluate resource reference helpers."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from intent_claw.agent.resources import load_intent_claw_prompt_asset

from intent_claw.models.checkpoint import (  # noqa: F401
    DEFAULT_EVALUATE_MODE,
    EvaluateMode,
    normalize_evaluate_mode,
)

PROMPT_REF_PREFIX = "prompt:"
SKILL_REF_PREFIX = "skill:"
BARE_PROMPT_NAME_RE = re.compile(r"^[\w.-]+$")


class TaskEvaluateConfig(BaseModel):
    """Validated evaluate configuration — all fields are typed, no normalization needed."""

    model_config = ConfigDict(extra="forbid")

    default_evaluate_mode: EvaluateMode = DEFAULT_EVALUATE_MODE
    default_evaluate_resources: list[str] = Field(default_factory=list)
    node_evaluate_modes: dict[str, EvaluateMode] = Field(default_factory=dict)
    node_evaluate_resources: dict[str, list[str]] = Field(default_factory=dict)

    @classmethod
    def build(
        cls,
        *,
        default_evaluate_mode: EvaluateMode = DEFAULT_EVALUATE_MODE,
        default_evaluate_resources: list[str] | None = None,
        node_evaluate_modes: dict[str, EvaluateMode] | None = None,
        node_evaluate_resources: dict[str, list[str]] | None = None,
    ) -> TaskEvaluateConfig:
        """Construct from typed inputs, applying business rules.

        Rules:
        - node has resources but no mode → infer "autoapprove"
        - node mode is not "autoapprove" → drop its resources
        - default mode is not "autoapprove" → drop default resources
        """
        modes = dict(node_evaluate_modes) if node_evaluate_modes else {}
        resources = dict(node_evaluate_resources) if node_evaluate_resources else {}

        for node_id in list(resources):
            if node_id not in modes:
                modes[node_id] = "autoapprove"

        for node_id, mode in list(modes.items()):
            if mode != "autoapprove":
                resources.pop(node_id, None)

        return cls(
            default_evaluate_mode=default_evaluate_mode,
            default_evaluate_resources=(
                default_evaluate_resources or []
                if default_evaluate_mode == "autoapprove"
                else []
            ),
            node_evaluate_modes=modes,
            node_evaluate_resources=resources,
        )

    def effective_modes(self, node_ids: list[str]) -> dict[str, EvaluateMode]:
        """Expand per-node modes for a set of action nodes."""
        return {
            nid: self.node_evaluate_modes.get(nid, self.default_evaluate_mode)
            for nid in node_ids
        }

    def effective_criteria(
        self,
        node_ids: list[str],
        *,
        config_root: Path | None = None,
        resource_root: Path | None = None,
    ) -> dict[str, str]:
        """Load resource content for autoapprove nodes."""
        criteria: dict[str, str] = {}

        for node_id in node_ids:
            mode = self.node_evaluate_modes.get(node_id, self.default_evaluate_mode)
            if mode != "autoapprove":
                continue

            refs = (
                self.node_evaluate_resources.get(node_id, [])
                if node_id in self.node_evaluate_modes
                else self.default_evaluate_resources
            )
            if not refs:
                continue

            blocks = resolve_task_resource_blocks(
                refs,
                config_root=config_root,
                resource_root=resource_root,
                literal_fallback=True,
            )
            if blocks:
                criteria[node_id] = "\n\n".join(
                    f"[{label}]\n{text}" for label, text in blocks
                )

        return criteria


# ── Compatibility wrapper ────────────────────────────────────────────

def canonicalize_task_evaluate_config(**kwargs: object) -> TaskEvaluateConfig:
    """Compatibility wrapper for TaskEvaluateConfig.build()."""
    return TaskEvaluateConfig.build(**kwargs)  # type: ignore[arg-type]


# ── Resource ref parsing ─────────────────────────────────────────────


def parse_task_resource_ref(value: str) -> tuple[str, str] | None:
    ref = value.strip()
    if not ref:
        return None
    if ref.startswith(SKILL_REF_PREFIX):
        name = ref[len(SKILL_REF_PREFIX):].strip()
        return ("skill", name) if name else None
    if ref.startswith(PROMPT_REF_PREFIX):
        name = ref[len(PROMPT_REF_PREFIX):].strip()
        return ("prompt", name) if name else None
    if BARE_PROMPT_NAME_RE.fullmatch(ref):
        return ("prompt", ref)
    return None


def canonical_task_resource_ref(value: str) -> str:
    ref = value.strip()
    if not ref:
        return ""
    parsed = parse_task_resource_ref(ref)
    if parsed is None:
        return ref
    kind, name = parsed
    prefix = SKILL_REF_PREFIX if kind == "skill" else PROMPT_REF_PREFIX
    return f"{prefix}{name}"


def normalize_task_resource_list(value: object) -> list[str]:
    """Parse raw input into deduplicated resource ref list (input boundary only)."""
    if isinstance(value, list):
        raw_items = value
    elif isinstance(value, str):
        raw_items = [value]
    else:
        return []

    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, str):
            continue
        ref = item.strip()
        if not ref:
            continue
        key = canonical_task_resource_ref(ref)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(ref)
    return normalized


# ── Resource content loading ─────────────────────────────────────────


def resolve_task_resource_content(
    ref: str,
    *,
    config_root: Path | None = None,
    resource_root: Path | None = None,
    literal_fallback: bool = False,
) -> tuple[str, str] | None:
    stripped_ref = ref.strip()
    parsed = parse_task_resource_ref(ref)
    if parsed is None:
        if (
            literal_fallback
            and stripped_ref
            and not stripped_ref.startswith(PROMPT_REF_PREFIX)
            and not stripped_ref.startswith(SKILL_REF_PREFIX)
        ):
            return ("Inline Criteria", stripped_ref)
        return None

    kind, name = parsed
    if kind == "prompt":
        text = load_intent_claw_prompt_asset(
            name,
            config_root=config_root,
            resource_root=resource_root,
        ).strip()
        if text:
            return (f"Prompt Resource: {name}", text)
        if (
            literal_fallback
            and not stripped_ref.startswith(PROMPT_REF_PREFIX)
            and not BARE_PROMPT_NAME_RE.fullmatch(stripped_ref)
        ):
            return ("Inline Criteria", ref.strip())
        return None

    if config_root is None:
        return None

    from intent_core.runtime.skills import SkillResolver

    resolver = SkillResolver(config_root)
    text = (resolver.get_skill_content(name) or "").strip()
    if not text:
        return None
    return (f"Skill Resource: {name}", text)


def resolve_task_resource_blocks(
    refs: list[str],
    *,
    config_root: Path | None = None,
    resource_root: Path | None = None,
    literal_fallback: bool = False,
) -> list[tuple[str, str]]:
    blocks: list[tuple[str, str]] = []
    for ref in refs:
        resolved = resolve_task_resource_content(
            ref,
            config_root=config_root,
            resource_root=resource_root,
            literal_fallback=literal_fallback,
        )
        if resolved is not None:
            blocks.append(resolved)
    return blocks
