"""Composable prompt building primitives.

Two-layer architecture:

- ``PromptSection`` (BaseModel): knows how to build its content from a compile context.
- ``PromptCompiler`` (BaseModel): holds a list of sections, collects their output,
  renders via ``MarkdownPromptRenderer`` (default) or ``XmlPromptRenderer``.
"""

from __future__ import annotations

from collections import OrderedDict
import inspect
from pathlib import Path
from typing import Literal, Protocol, cast, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from intent_config import AideConfig

from intent_core.models.edge import Edge
from intent_core.models.agent import AgentResponse
from intent_core.models.graph import SubGraph
from intent_core.models.node import Node
from intent_core.models.prompt import Prompt
from intent_core.models.types import RuntimeMap
from intent_core.prompt_loader import PromptLoader
from intent_core.runtime.context import IntentContext
from intent_core.runtime.skills import SkillResolver, SkillsLoader

MergeMode = Literal["append", "replace"]
PromptMode = Literal["system", "user"]


@runtime_checkable
class CheckpointPromptPort(Protocol):
    """Minimal view of a ``Checkpoint`` needed for prompt rendering."""

    kind: str
    title: str
    content: str
    human_feedback: str
    entity_id: str


@runtime_checkable
class SessionPromptPort(Protocol):
    id: str
    checkpoints: list[CheckpointPromptPort]


class MemoryEntryPromptPort(Protocol):
    content: str
    score: float | None


@runtime_checkable
class MemoryPromptPort(Protocol):
    def read_long_term(self) -> str: ...
    async def recall(self, query: str, limit: int = 5) -> list[MemoryEntryPromptPort]: ...


@runtime_checkable
class MemoryLoaderPromptPort(Protocol):
    async def load_context(self, memory: MemoryPromptPort, user_message: str) -> str: ...


@runtime_checkable
class ClawPromptPort(Protocol):
    current_channel: str
    current_session_id: str
    prompt_resource_root: Path | None
    workspace_name: str
    delegation_brief: str
    request_metadata: RuntimeMap

    @property
    def bound_workspace(self) -> str: ...

    @property
    def has_binding_info(self) -> bool: ...

    @property
    def context_scope(self) -> str: ...

    @property
    def binding_required(self) -> bool | None: ...


class RuntimeToolContract(BaseModel):
    """Runtime-visible callable contract rendered into ACTION prompts."""

    name: str
    signature: str
    description: str = ""


# ---------------------------------------------------------------------------
# Compile context — shared by all prompt types (system, chat, APG)
# ---------------------------------------------------------------------------


class PromptCompileContext(BaseModel):
    """Unified context shared by all prompt section builders.

    Fields are grouped by usage:

    - **Common**: ``mode``, workspace paths, ``user_message``
    - **System prompt**: ``session``, ``skills``, ``config``,
      ``memory``, ``memory_loader``, ``claw``
    - **Node prompt**: ``node``, ``edges``, ``graph``, ``intent_context``,
      ``resource_root``, ``skill_resolver``
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    # --- Common ---
    mode: PromptMode = "user"
    workspace: Path | None = None
    config_root: Path | None = None
    project_root: Path | None = None
    resource_root: Path | None = None
    user_message: str = ""
    extra: RuntimeMap = Field(default_factory=dict)
    task_tools: list[str] = Field(default_factory=list)
    task_skills: list[str] = Field(default_factory=list)
    task_tool_contracts: list[RuntimeToolContract] = Field(default_factory=list)

    # --- Prompt loader (unified jinja2 renderer) ---
    prompt_loader: PromptLoader | None = Field(default=None, exclude=True)

    # --- System prompt (injected at runtime) ---
    # Cross-package fields use core-owned ``@runtime_checkable`` Protocols so
    # intent_core does not need runtime imports from intent_claw.
    session: SessionPromptPort | None = Field(default=None, exclude=True)
    skills: SkillsLoader | None = Field(default=None, exclude=True)
    config: AideConfig | None = Field(default=None, exclude=True)
    memory: MemoryPromptPort | None = Field(default=None, exclude=True)
    memory_loader: MemoryLoaderPromptPort | None = Field(default=None, exclude=True)
    claw: ClawPromptPort | None = Field(default=None, exclude=True)
    skill_resolver: SkillResolver | None = Field(default=None, exclude=True)

    # --- Node prompt ---
    node: Node | None = None
    edges: list[Edge] = Field(default_factory=list)
    graph: SubGraph | None = None
    intent_context: IntentContext | None = None
    previous_action_result: AgentResponse | None = None

    def extra_mapping(self, key: str) -> RuntimeMap:
        value = self.extra.get(key)
        return cast(RuntimeMap, value) if isinstance(value, dict) else {}

    @property
    def request_metadata(self) -> RuntimeMap:
        if self.claw is not None:
            return self.claw.request_metadata
        return self.extra_mapping("request_metadata")

    # Typed accessors for claw-injected fields are defined in
    # intent_claw.agent.types (avoids core → claw dependency).
    # Claw code accesses these fields directly: ctx.session, ctx.skills, etc.


# ---------------------------------------------------------------------------
# BuiltSection — pure data produced by PromptSection.build(), consumed by renderer
# ---------------------------------------------------------------------------


class BuiltSection(BaseModel):
    """A compiled prompt section ready for rendering."""

    name: str
    text: str
    priority: int = 100
    merge_mode: MergeMode = "append"


# ---------------------------------------------------------------------------
# PromptSection — base class for all section builders
# ---------------------------------------------------------------------------


class PromptSection(BaseModel):
    """Base class for prompt sections.

    Subclass and override ``build`` to produce section content.
    Return an empty string to skip the section.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    priority: int = 100
    merge_mode: MergeMode = "append"

    async def build(self, ctx: PromptCompileContext) -> str:
        """Build section content. Override in subclasses."""
        return ""


class TemplateSection(PromptSection):
    """PromptSection backed by a jinja2 template loaded via ``PromptLoader``.

    Subclasses declare ``template_name`` and override ``template_vars(ctx)``
    to supply template variables. The template is rendered from the
    ``PromptLoader`` attached to the compile context.
    """

    template_name: str

    async def build(self, ctx: PromptCompileContext) -> str:
        loader = ctx.prompt_loader
        if loader is None:
            return ""
        return loader.render(self.template_name, **self.template_vars(ctx))

    def template_vars(self, ctx: PromptCompileContext) -> RuntimeMap:
        """Override to supply template variables from the compile context."""
        return {}


# ---------------------------------------------------------------------------
# Renderer
# ---------------------------------------------------------------------------


class PromptRenderer(Protocol):
    """Render built sections into a string."""

    def render(self, sections: list[BuiltSection]) -> str: ...


def _merge_sections(sections: list[BuiltSection]) -> OrderedDict[str, BuiltSection]:
    """Sort by priority and merge sections with the same name."""
    merged: OrderedDict[str, BuiltSection] = OrderedDict()
    for section in sorted(sections, key=lambda item: item.priority):
        text = section.text.strip()
        if not text:
            continue
        existing = merged.get(section.name)
        if existing is None or section.merge_mode == "replace":
            merged[section.name] = BuiltSection(
                name=section.name,
                text=text,
                priority=section.priority,
                merge_mode=section.merge_mode,
            )
            continue
        merged[section.name] = BuiltSection(
            name=existing.name,
            text=f"{existing.text}\n\n{text}",
            priority=existing.priority,
            merge_mode=existing.merge_mode,
        )
    return merged


class XmlPromptRenderer:
    """Render prompt sections as XML via the ``Prompt`` helper.

    Kept for event serialization; no longer the default for prompt compilation.
    """

    def render(self, sections: list[BuiltSection]) -> str:
        merged = _merge_sections(sections)
        prompt = Prompt()
        for section in merged.values():
            prompt.add(section.name, section.text)
        return prompt.to_xml()


class MarkdownPromptRenderer:
    """Render prompt sections as markdown headings."""

    def render(self, sections: list[BuiltSection]) -> str:
        merged = _merge_sections(sections)
        parts: list[str] = []
        for section in merged.values():
            parts.append(f"# {section.name}\n\n{section.text}")
        return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# PromptCompiler — unified compiler for all prompt types
# ---------------------------------------------------------------------------


class PromptCompiler(BaseModel):
    """Compile prompts by collecting section content and rendering.

    Usage::

        compiler = PromptCompiler(sections=[
            RoleSection(...),
            RulesSection(...),
        ])
        result = await compiler.compile(ctx)
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    sections: list[PromptSection] = Field(default_factory=list)
    renderer: MarkdownPromptRenderer = Field(default_factory=MarkdownPromptRenderer)

    async def compile(self, ctx: PromptCompileContext) -> str:
        """Compile prompt by collecting all sections and rendering."""
        built = await self._collect(ctx)
        return self.renderer.render(built)

    async def _collect(self, ctx: PromptCompileContext) -> list[BuiltSection]:
        result: list[BuiltSection] = []
        for section in self.sections:
            built = section.build(ctx)
            text = await built if inspect.isawaitable(built) else built
            if text and text.strip():
                result.append(BuiltSection(
                    name=section.name,
                    text=text.strip(),
                    priority=section.priority,
                    merge_mode=section.merge_mode,
                ))
        return result


__all__ = [
    "BuiltSection",
    "CheckpointPromptPort",
    "ClawPromptPort",
    "MarkdownPromptRenderer",
    "MemoryEntryPromptPort",
    "MemoryLoaderPromptPort",
    "MemoryPromptPort",
    "PromptCompileContext",
    "PromptCompiler",
    "PromptRenderer",
    "PromptSection",
    "RuntimeToolContract",
    "SessionPromptPort",
    "TemplateSection",
    "XmlPromptRenderer",
]
