"""Workspace-specific prompt sections.

These sections depend on intent_claw and are registered into node/system
compilers by intent_claw instead of living in intent_core.

Section taxonomy (4 categories, shared with context.py and compiler.py):

  Identity  — who am I (static per session)
  Resource  — what knowledge/tools do I have (loaded from disk/config)
  Environment — where/when am I (runtime context)
  Intent    — what should I do this turn (per-turn workflow state)

Sections in this file:

  ResourceSection   — [Resource] Node-level reference: task_md + bound prompt assets
  SkillProtocolSection — [Resource] Skill usage protocol (system prompt, mechanism)
  SkillListingSection  — [Resource] Skill catalog with [active]/[available] tags (context)
  NodeSkillsSection    — [Resource] Node-level skill listing from graph/node metadata
  IntentStateSection — [Intent]   Workflow state: delegation brief + checkpoint resume

Note: ToolDocSection was removed — tool guidance is now carried by each tool's
own DocModel.description (subagent, checkpoint, evaluation tools).

Checkpoint data flow:
  submit_checkpoint → Checkpoint in mailbox + CheckpointSubmittedEvent
  → IOA subscriber persists to IOA space
  → EvalNode decides auto-approve vs pause
  → checkpoint feedback route writes the human reply to IOA and resumes session
  → resume publishes CheckpointFeedbackEvent for local session state
  → IntentStateSection renders session.checkpoints (each with feedback or empty)

Delegation data flow:
  SessionScheduler._run_spawn → _current_delegation ContextVar
  → ContextBuilder._build_prompt_context extracts into ClawContext
  → IntentStateSection reads ctx.claw.delegation_brief
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Protocol, cast

from intent_core.models.node import NodeType
from intent_core.models.types import RuntimeMap
from intent_core.prompting import PromptCompileContext, PromptSection

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from intent_core.runtime.skills import Skill, SkillResolver


class _SupportsSkillsCatalog(Protocol):
    skills: dict[str, "Skill"]
    skills_dir: Path


# ---------------------------------------------------------------------------
# Resource — "what knowledge and tools do I have"
# ---------------------------------------------------------------------------


class ResourceSection(PromptSection):
    """Node-level reference material: task docs + bound prompt assets.

    Merges the former ApgTaskDocSection and ApgBoundPromptSection.
    """

    name: str = "node-resources"
    priority: int = 20

    async def build(self, ctx: PromptCompileContext) -> str:
        parts: list[str] = []

        # 1. Task markdown from graph metadata
        graph = ctx.graph
        if graph is not None and ctx.node is not None and ctx.node.type != NodeType.INTENTION:
            task_md = str(graph.metadata.get("task_md") or "").strip()
            if task_md:
                parts.append(task_md)

        # 2. Bound prompt resource files per node binding
        node = ctx.node
        if node is not None and graph is not None:
            prompt_names: list[str] = []
            task_bindings = graph.metadata.get("node_context")
            if isinstance(task_bindings, dict):
                raw = task_bindings.get(node.id)
                if isinstance(raw, list):
                    for item in raw:
                        text = str(item).strip()
                        if not text:
                            continue
                        if text.startswith("prompt:"):
                            prompt_names.append(text[len("prompt:"):].strip())
                        elif not text.startswith("skill:"):
                            prompt_names.append(text)

            raw_node_prompts = node.metadata.get("prompt_resources")
            if isinstance(raw_node_prompts, list):
                prompt_names.extend(
                    str(item).strip() for item in raw_node_prompts if str(item).strip()
                )

            prompt_names = list(dict.fromkeys(name for name in prompt_names if name))
            loader = ctx.prompt_loader
            if prompt_names and loader is not None:
                render_kwargs = dict(ctx.request_metadata)
                workspace_name = ctx.claw.workspace_name if ctx.claw is not None else ""
                if workspace_name:
                    render_kwargs.setdefault("workspace_name", workspace_name)
                for prompt_name in prompt_names:
                    text = loader.render(prompt_name, **render_kwargs)
                    if text:
                        parts.append(f"[Prompt Resource: {prompt_name}]\n{text}")

        return "\n\n".join(parts)


# ToolDocSection removed — tool guidance is now carried by each tool's own
# DocModel.description (see subagent docstring, checkpoint tool docstrings).
# Dynamic content like role listings is built at tool registration time.


class SkillProtocolSection(PromptSection):
    """Skill usage protocol — mechanism-level rules for system prompt.

    Tells the model *how* to interact with skills without listing them.
    The actual skill listing lives in ``SkillListingSection`` (content layer).
    """

    name: str = "skill-protocol"
    priority: int = 55

    async def build(self, ctx: PromptCompileContext) -> str:
        if ctx.node is not None:
            return ""
        skills = ctx.skills
        if skills is None or not skills.skills:
            return ""
        selected_skills = {name.strip() for name in ctx.task_skills if name.strip()}
        if selected_skills.intersection(skills.skills):
            return (
                "Skills are reusable workspace prompt assets.\n"
                "- Skills marked [active] are part of the workspace contract. "
                "Read the skill content via read_skill(name) before following it. "
                "Do not assume content from name alone.\n"
                "- Skills marked [available] can be read when the task context matches.\n"
                "- Use read_skill(name) inside python_exec to retrieve skill content on demand."
            )
        allowed_tools = {name.strip() for name in ctx.task_tools if name.strip()}
        if allowed_tools and not any(
            slug in allowed_tools or allowed_tools.intersection(skill.requires.tools)
            for slug, skill in skills.skills.items()
        ):
            return ""
        return (
            "Skills are reusable workspace prompt assets.\n"
            "- Skills marked [active] are part of the workspace contract. "
            "Read the skill content via read_skill(name) before following it. "
            "Do not assume content from name alone.\n"
            "- Skills marked [available] can be read when the task context matches.\n"
            "- Use read_skill(name) inside python_exec to retrieve skill content on demand."
        )


class SkillListingSection(PromptSection):
    """Skill catalog — content-level listing for hidden context layer.

    Lists available skills with [active] / [available] tags.
    ``always=true`` skills are marked [active] but their body is NOT injected;
    the model reads them on demand via ``read_skill()``.
    """

    name: str = "skills"
    priority: int = 30

    @staticmethod
    def _workspace_skill_entries(
        ctx: PromptCompileContext,
        skills: _SupportsSkillsCatalog,
    ) -> list[tuple[str, "Skill"]]:
        entries = list(skills.skills.items())
        skills_dir = skills.skills_dir
        candidate_dir: Path | None = None
        candidate_dir = skills_dir.resolve()
        if candidate_dir is None and ctx.config_root is not None:
            candidate_dir = (ctx.config_root / "skills").resolve()
        elif candidate_dir is None and ctx.workspace is not None:
            candidate_dir = (ctx.workspace / "skills").resolve()

        if candidate_dir is None:
            return entries

        local_entries: list[tuple[str, "Skill"]] = []
        for slug, skill in entries:
            try:
                if skill.path.resolve().is_relative_to(candidate_dir):
                    local_entries.append((slug, skill))
            except Exception:
                continue
        return local_entries or entries

    @staticmethod
    def _task_skill_entries(
        ctx: PromptCompileContext,
        skills: _SupportsSkillsCatalog,
    ) -> list[tuple[str, "Skill"]]:
        selected_skills = {name.strip() for name in ctx.task_skills if name.strip()}
        selected_entries = [
            (slug, skill)
            for slug, skill in skills.skills.items()
            if slug in selected_skills
        ]
        allowed_tools = {name.strip() for name in ctx.task_tools if name.strip()}
        if not allowed_tools:
            if selected_entries:
                return selected_entries
            return SkillListingSection._workspace_skill_entries(ctx, skills)
        tool_entries = [
            (slug, skill)
            for slug, skill in skills.skills.items()
            if slug in allowed_tools or allowed_tools.intersection(skill.requires.tools)
        ]
        entries: list[tuple[str, "Skill"]] = []
        seen: set[str] = set()
        for slug, skill in tool_entries + selected_entries:
            if slug in seen:
                continue
            seen.add(slug)
            entries.append((slug, skill))
        return entries

    async def build(self, ctx: PromptCompileContext) -> str:
        if ctx.node is not None:
            return ""
        from intent_claw.skills.loader import SkillsLoader

        skills: SkillsLoader | None = ctx.skills
        if skills is None:
            return ""
        skill_entries = self._task_skill_entries(ctx, skills)
        if not skill_entries:
            return ""

        lines: list[str] = ["Available skills:"]
        for slug, skill in skill_entries:
            tag = "[active]" if skill.always else "[available]"
            avail = "" if skill.eligibility.available else " (unavailable)"
            desc = skill.description or slug
            lines.append(f"- {slug}: {desc} {tag}{avail}")
        return "\n".join(lines)


class NodeSkillsSection(PromptSection):
    """Node-level skill listing — graph/node metadata skills for node prompt."""

    name: str = "skills"
    priority: int = 140

    async def build(self, ctx: PromptCompileContext) -> str:
        resolver = cast("SkillResolver | None", ctx.skill_resolver)
        node = ctx.node
        graph = ctx.graph
        if node is None or graph is None or resolver is None:
            return ""
        graph_skills_value = graph.metadata.get("skills")
        graph_skills = (
            [str(name) for name in graph_skills_value]
            if isinstance(graph_skills_value, list)
            else []
        )
        node_skills_value = node.metadata.get("skills")
        node_skills = (
            [str(name) for name in node_skills_value]
            if isinstance(node_skills_value, list)
            else []
        )
        skill_names = list(dict.fromkeys(graph_skills + node_skills))
        if not skill_names:
            return ""

        from intent_claw.tools.skill_tools import build_skill_context

        return build_skill_context(resolver, skill_names)


# ---------------------------------------------------------------------------
# Intent — "what should I do this turn"
# ---------------------------------------------------------------------------


class IntentStateSection(PromptSection):
    """Per-turn workflow intent state: delegation context + checkpoint/HITL resume.

    Merges the former CheckpointStateSection and DelegationBriefSection.
    Delegation data is read from ctx.claw (populated at context build time),
    not from the _current_delegation ContextVar.
    """

    name: str = "intent-state"
    priority: int = 88  # overridden per compiler (88 for system, 25 for node)

    _MAX_CONTENT_CHARS: ClassVar[int] = 3000

    @classmethod
    def _trim(cls, value: str) -> str:
        text = value.strip()
        if len(text) <= cls._MAX_CONTENT_CHARS:
            return text
        return text[: cls._MAX_CONTENT_CHARS].rstrip() + "\n... (truncated)"

    async def build(self, ctx: PromptCompileContext) -> str:
        parts: list[str] = []

        # 1. Delegation context (from ctx.claw, populated at ctx build time)
        self._render_delegation(ctx, parts)

        # 2. Checkpoint / HITL resume state
        self._render_checkpoint(ctx, parts)

        return "\n".join(parts)

    def _render_delegation(self, ctx: PromptCompileContext, parts: list[str]) -> None:
        claw = ctx.claw
        if claw is None:
            return
        if claw.delegation_brief:
            parts.append(claw.delegation_brief)

    def _render_checkpoint(self, ctx: PromptCompileContext, parts: list[str]) -> None:
        session = ctx.session
        checkpoints = list(session.checkpoints) if session is not None else []
        if not checkpoints and ctx.intent_context is not None:
            checkpoints = list(ctx.intent_context.peek_list("checkpoints"))
        if not checkpoints:
            return

        parts.append("Checkpoints from the most recent action:")
        for cp in checkpoints:
            title = cp.title or "(untitled)"
            kind = cp.kind or "checkpoint"
            parts.append(f"- {kind}: `{title}`")
            if cp.content:
                parts.extend(["", self._trim(cp.content)])
            if cp.human_feedback:
                parts.extend(["", "Reviewer reply:", "", self._trim(cp.human_feedback)])
            else:
                parts.append("(awaiting review)")
            parts.append("")
