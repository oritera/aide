"""System-prompt sections and the ``ContextBuilder`` orchestrator.

The system prompt is compiled once per request and shared by all
nodes during pattern execution.

Sections in this file (system compiler, compiled once):

  IdentitySection       — [Identity]    Agent identity + behavioral rules
                          Loads identity_claw.md from disk (cached).
  WorkspaceFilesSection — [Resource]    AGENTS.md, SOUL.md, USER.md, etc.
                          Read from config_root at compile time.
  MemorySection         — [Resource]    Long-term memory + context recall
                          Vector recall via memory_loader.
  EnvironmentSection    — [Environment] Workspace paths, channel, session metadata
                          Pure ctx read, no I/O.
  SkillProtocolSection  — [Resource]    Skill usage protocol (system prompt)
  SkillListingSection   — [Resource]    Skill catalog (context prompt)
  IntentStateSection    — [Intent]      (imported from sections.py)
"""

from __future__ import annotations
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar

from pydantic import PrivateAttr

from intent_core.prompting import (
    PromptCompileContext,
    PromptCompiler,
    PromptSection,
)
from intent_core.runtime.system_prompt import runtime_context_text
from intent_claw.agent.resources import load_intent_claw_prompt_asset
from intent_claw.agent.sections import (
    IntentStateSection,
    SkillListingSection,
    SkillProtocolSection,
)

if TYPE_CHECKING:
    from intent_config import AideConfig
    from intent_claw.memory.loader import MemoryLoader
    from intent_claw.memory.markdown import MarkdownMemory
    from intent_claw.models.session import Session
    from intent_claw.skills.loader import SkillsLoader


# ---------------------------------------------------------------------------
# Identity — "who am I"
# ---------------------------------------------------------------------------


class IdentitySection(PromptSection):
    """Agent identity + core behavioral rules.

    Loads a markdown prompt asset by name with shared cache.
    """

    name: str = "identity"
    priority: int = 10
    prompt_name: str = "identity_claw"
    _cache: dict[str, str] = PrivateAttr(default_factory=dict)

    def __init__(self, _cache: dict[str, str] | None = None, **data: object) -> None:
        super().__init__(**data)
        if _cache is not None:
            self._cache = _cache

    async def build(self, ctx: PromptCompileContext) -> str:
        resource_root = ctx.claw.prompt_resource_root if ctx.claw is not None else None
        return load_intent_claw_prompt_asset(
            self.prompt_name,
            config_root=ctx.config_root,
            resource_root=resource_root,
            cache=self._cache,
        )


# ---------------------------------------------------------------------------
# Resource — "what knowledge do I have"
# ---------------------------------------------------------------------------


class WorkspaceFilesSection(PromptSection):
    """Workspace-local instruction files (AGENTS.md, SOUL.md, etc.)."""

    WORKSPACE_FILES: ClassVar[list[str]] = [
        "AGENTS.md", "SOUL.md", "USER.md", "TOOLS.md", "IDENTITY.md",
    ]
    MAX_CHARS: ClassVar[int] = 20_000

    name: str = "workspace-files"
    priority: int = 40

    async def build(self, ctx: PromptCompileContext) -> str:
        parts: list[str] = []
        total = 0
        base = ctx.config_root or ctx.workspace
        if base is None:
            return ""
        for fname in self.WORKSPACE_FILES:
            path = base / fname
            if not path.exists():
                continue
            text = path.read_text(encoding="utf-8")
            if total + len(text) > self.MAX_CHARS:
                text = text[: self.MAX_CHARS - total] + "\n... (truncated)"
            parts.append(text)
            total += len(text)
            if total >= self.MAX_CHARS:
                break
        return "\n\n".join(parts)


class MemorySection(PromptSection):
    """Reusable experience recall + runtime shared memory."""

    name: str = "memory"
    priority: int = 65

    async def build(self, ctx: PromptCompileContext) -> str:
        parts: list[str] = []

        memory = ctx.memory
        memory_loader = ctx.memory_loader
        if memory is not None and memory_loader is not None:
            memory_context = await memory_loader.load_context(memory, ctx.user_message)
            if memory_context:
                parts.append(memory_context)

        return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Environment — "where/when am I"
# ---------------------------------------------------------------------------


def _split_session_identity(value: str) -> tuple[str, str]:
    if ":" in value:
        channel, session_id = value.split(":", 1)
        return channel, session_id
    return "", value


class EnvironmentSection(PromptSection):
    """Workspace paths, channel, session metadata."""

    name: str = "environment"
    priority: int = 80

    def build(self, ctx: PromptCompileContext) -> str:
        root = ctx.project_root or ctx.workspace

        parts: list[str] = []
        if root is not None:
            root_label = "project root" if ctx.project_root is not None else "workspace root"
            tool_scope = "Task-approved tools" if ctx.task_tools else "All tools"
            parts.append(
                f"{tool_scope} are available in python_exec without import.\n"
                f"Relative paths and cwd use the {root_label}: `{root}`.\n"
                "Use `help(<tool>)` or `dir()` to discover available tools and signatures."
            )

        lines: list[str] = []
        lines.append(runtime_context_text(cwd=root))

        if ctx.workspace:
            lines.append("")
            lines.append(f"- Workspace Root: `{ctx.workspace}`")
        if root:
            lines.append(f"- Project Root: `{root}`")
        if ctx.config_root and ctx.config_root != ctx.workspace:
            lines.append(f"- Config Root: `{ctx.config_root}`")

        claw = ctx.claw
        request_metadata = ctx.request_metadata
        session = ctx.session

        fallback_channel = ""
        fallback_session_id = ""
        if session is not None:
            fallback_channel, fallback_session_id = _split_session_identity(
                session.id
            )

        current_channel = (
            (claw.current_channel if claw else "")
            or request_metadata.get("channel")
            or fallback_channel
        )
        current_session_id = (
            (claw.current_session_id if claw else "")
            or request_metadata.get("session_id")
            or fallback_session_id
        )

        if current_channel:
            lines.append(f"- source_channel: `{current_channel}`")
        if current_session_id:
            lines.append(f"- session_id: `{current_session_id}`")

        if claw is not None:
            typed_fields = {
                "task_id": claw.task_id,
                "task_name": claw.task_name,
                "task_pattern": claw.task_pattern,
                "workspace_name": claw.workspace_name,
            }
            for field, value in typed_fields.items():
                if value:
                    lines.append(f"- {field}: `{value}`")

        parts.append("\n".join(lines))
        return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# ContextBuilder — assembles system prompt from sections
# ---------------------------------------------------------------------------


class ContextBuilder:
    """Assemble the claw system prompt using ``PromptCompiler``.

    The system prompt is compiled once per request and shared by all
    APG nodes during pattern execution.
    """

    def __init__(
        self,
        workspace: Path,
        memory: MarkdownMemory,
        memory_loader: MemoryLoader,
        config: AideConfig,
        skills: SkillsLoader | None = None,
        workspace_name: str = "",
        project_root: Path | None = None,
        config_root: Path | None = None,
        resource_root: Path | None = None,
    ) -> None:
        self.workspace = workspace
        self.workspace_name = workspace_name
        self.config_root = config_root
        self.project_root = project_root
        self.resource_root = resource_root
        self.memory = memory
        self.memory_loader = memory_loader
        self.config = config
        self.skills = skills

        self._prompt_assets: dict[str, str] = {}
        self.system_compiler = PromptCompiler(sections=[
            # Identity
            IdentitySection(_cache=self._prompt_assets),   # 10
            # Resource — mechanism only
            SkillProtocolSection(),                         # 55
            # Environment
            EnvironmentSection(),                           # 80
            # Intent
            IntentStateSection(),                           # 88
        ])

        self.context_compiler = PromptCompiler(sections=[
            # Content — hidden context layer
            WorkspaceFilesSection(),                        # 40
            SkillListingSection(),                          # 30
            MemorySection(),                                # 65
        ])

    # -- Prompt context construction ----------------------------------------

    def _build_prompt_context(
        self,
        session: Session,
        user_message: str,
        *,
        mode: str,
        active_memory: MarkdownMemory | None = None,
        task_tools: list[str] | None = None,
        task_skills: list[str] | None = None,
    ) -> PromptCompileContext:
        from intent_claw.agent.types import ClawContext
        from intent_claw.models.subagent import get_delegation_context
        from intent_claw.tools.context import (
            _current_workspace_manager,
            get_binding,
            get_channel,
            get_metadata,
            get_session_id,
        )

        current_channel = get_channel() or ""
        current_session_id = get_session_id() or ""
        request_metadata = get_metadata()

        from intent_claw.context import current_request_context as _current_req
        _req = _current_req()
        ingress_session_id = _req.ingress_session_id if _req is not None else ""
        if not ingress_session_id:
            ingress_session_id = str(request_metadata.get("ingress_session_id") or "")

        current_bound_workspace = ""
        manager = _current_workspace_manager.get(None)
        if manager is not None and current_channel and ingress_session_id:
            bound = manager.find_workspace_by_binding(current_channel, ingress_session_id)
            current_bound_workspace = bound.name if bound is not None else ""

        # Extract delegation context from ContextVar into typed fields
        delegation = get_delegation_context()
        delegation_brief = (delegation.delegation_brief or "") if delegation else ""

        claw_ctx = ClawContext(
            current_channel=current_channel,
            current_session_id=current_session_id,
            current_bound_workspace=current_bound_workspace,
            request_metadata=request_metadata,
            binding_meta=get_binding(),
            prompt_resource_root=self.resource_root,
            workspace_name=self.workspace_name or (self.workspace.name if self.workspace else ""),
            task_id=_req.task_id if _req is not None else "",
            task_name=_req.task_name if _req is not None else "",
            task_pattern=_req.task_pattern if _req is not None else "",
            delegation_brief=delegation_brief,
            delegation_messages=[],
        )

        return PromptCompileContext(
            mode=mode,
            workspace=self.workspace,
            config_root=self.config_root,
            project_root=self.project_root,
            resource_root=self.resource_root,
            skills=self.skills,
            config=self.config,
            session=session,
            user_message=user_message,
            memory=active_memory or self.memory,
            memory_loader=self.memory_loader,
            claw=claw_ctx,
            task_tools=list(task_tools or []),
            task_skills=list(task_skills or []),
        )

    # -- Public API ---------------------------------------------------------

    async def build_system_prompt(
        self,
        session: Session,
        user_message: str,
        *,
        active_memory: MarkdownMemory | None = None,
        task_tools: list[str] | None = None,
        task_skills: list[str] | None = None,
    ) -> str:
        ctx = self._build_prompt_context(
            session,
            user_message,
            mode="system",
            active_memory=active_memory,
            task_tools=task_tools,
            task_skills=task_skills,
        )
        return await self.system_compiler.compile(ctx)

    async def build_context_prompt(
        self,
        session: Session,
        user_message: str,
        *,
        active_memory: MarkdownMemory | None = None,
        task_tools: list[str] | None = None,
        task_skills: list[str] | None = None,
    ) -> str:
        """Build hidden context prompt (content layer, sent as user message)."""
        ctx = self._build_prompt_context(
            session,
            user_message,
            mode="system",
            active_memory=active_memory,
            task_tools=task_tools,
            task_skills=task_skills,
        )
        return await self.context_compiler.compile(ctx)
