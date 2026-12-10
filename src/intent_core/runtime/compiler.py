"""Node prompt sections and compiler factory.

These are the base sections for per-node prompts (compiled once per node
during pattern execution). Workspace-specific sections are injected via
``extra_sections`` by intent_claw.

Sections in this file (node compiler base):

  NodeSection        — [Identity]    Node name + goal prompt
  UserIntentSection  — [Intent]      User's original intent text
  TurnContextSection — [Environment] Current time + binding + request metadata
  HeapSection        — [Intent]      Heap variable index (key + description)

Factory: ``create_node_compiler(extra_sections=[...])``
"""

from __future__ import annotations

from datetime import datetime, timezone
from intent_core.prompting import (
    PromptCompileContext,
    PromptCompiler,
    PromptSection,
)
from intent_core.models.node import NodeType


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _build_turn_context_lines(
    ctx: PromptCompileContext,
    *,
    include_binding: bool = True,
) -> list[str]:
    """Render per-turn dynamic request context."""
    now_utc = datetime.now(timezone.utc)
    local_tz = datetime.now().astimezone().tzname() or "UTC"

    lines = [
        f"- current_time: `{now_utc.strftime('%Y-%m-%d %H:%M')} UTC ({local_tz})`",
    ]

    claw = ctx.claw
    request_metadata = ctx.request_metadata

    if include_binding and claw is not None:
        bound = claw.bound_workspace
        if claw.has_binding_info:
            lines.append(f"- binding_state: `{'bound' if bound else 'unbound'}`")
            lines.append(f"- bound_workspace: `{bound or '(unbound)'}`")

        scope = claw.context_scope
        if scope:
            lines.append(f"- context_scope: `{scope}`")
        binding_req = claw.binding_required
        if binding_req is not None:
            lines.append(f"- binding_required: `{'true' if binding_req else 'false'}`")

    for field in ("from_workspace", "from_role", "project_id", "trigger"):
        value = str(request_metadata.get(field) or "").strip()
        if value:
            lines.append(f"- {field}: `{value}`")

    return lines


def _indent(text: str) -> str:
    return "\n".join(f"  {line}" if line else "" for line in text.splitlines())


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------


class TurnContextSection(PromptSection):
    """Per-turn dynamic metadata: current time, binding state, request fields."""

    name: str = "turn-context"
    priority: int = 10
    include_binding: bool = True

    def build(self, ctx: PromptCompileContext) -> str:
        return "\n".join(_build_turn_context_lines(ctx, include_binding=self.include_binding))


# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


class NodeSection(PromptSection):
    """Node identity: name + goal prompt."""

    name: str = "node"
    priority: int = 10

    def build(self, ctx: PromptCompileContext) -> str:
        node = ctx.node
        if node is None:
            return ""
        return f"{node.name}\n\n{node.prompt}"


# ---------------------------------------------------------------------------
# Intent
# ---------------------------------------------------------------------------


class UserIntentSection(PromptSection):
    """User's original intent text."""

    name: str = "user-intent"
    priority: int = 35

    def build(self, ctx: PromptCompileContext) -> str:
        return ctx.intent_context.user_intent if ctx.intent_context else ""


class HeapSection(PromptSection):
    """Heap variables passed between nodes. Renders key + description index."""

    name: str = "heap"
    priority: int = 70

    def build(self, ctx: PromptCompileContext) -> str:
        intent_context = ctx.intent_context
        if ctx.node is None or intent_context is None:
            return ""

        context_mode = "continuous"
        if ctx.graph is not None:
            context_mode = str(ctx.graph.metadata.get("context_mode") or "continuous")

        if context_mode == "isolated":
            return "Node context mode is isolated. Rely on the user intent, this node's goal, and any declared inputs."

        # Import here to avoid circular dependency at module level
        from mtp.runtime import heap_descriptions as _heap_descriptions

        descs = _heap_descriptions()
        lines: list[str] = []
        for key in intent_context.heap_keys():
            desc = descs.get(key)
            if desc:
                lines.append(f"- {key}: {desc}")
            else:
                value = intent_context.heap.get(key)
                if value is None:
                    lines.append(f"- {key}: (not set)")
                else:
                    lines.append(f"- {key}: ({type(value).__name__})")

        return "\n".join(lines)


class PreviousActionResultSection(PromptSection):
    """Latest semantic ACTION output for RESULT nodes."""

    name: str = "previous-action-result"
    priority: int = 65

    def build(self, ctx: PromptCompileContext) -> str:
        node = ctx.node
        result = ctx.previous_action_result
        if node is None or node.type != NodeType.RESULT or result is None:
            return ""

        parts: list[str] = []
        if result.title:
            parts.append(f"Title: {result.title}")
        if result.summary:
            parts.append(f"Summary: {result.summary}")
        parts.append("Use this latest action output as the source for the final response:")
        parts.append(result.to_markdown(max_len=4000))
        return "\n\n".join(parts)


class TaskToolContractSection(PromptSection):
    """Task-approved runtime tool signatures for ACTION nodes."""

    name: str = "task-tools"
    priority: int = 60

    def build(self, ctx: PromptCompileContext) -> str:
        node = ctx.node
        if node is None or node.type != NodeType.ACTION or not ctx.task_tool_contracts:
            return ""
        lines = ["Task-approved Python callables available inside `python_exec`:"]
        for contract in ctx.task_tool_contracts:
            lines.append(f"- `{contract.signature}`")
            if contract.description:
                lines.append(_indent(contract.description))
        lines.append(
            "Invoke these from `python_exec`; they are not native model tools. "
            "Use the shown parameter names and structured argument shapes exactly."
        )
        return "\n".join(lines)



# ---------------------------------------------------------------------------
# Compiler factory
# ---------------------------------------------------------------------------


def create_node_compiler(*, extra_sections: list[PromptSection] | None = None) -> PromptCompiler:
    """Create a ``PromptCompiler`` with node prompt sections.

    Workspace-specific sections (resources, skills, intent state) are
    injected via ``extra_sections`` by intent_claw.
    """
    sections: list[PromptSection] = [
        NodeSection(),
        UserIntentSection(),
        TurnContextSection(priority=50, include_binding=False),
        TaskToolContractSection(),
        PreviousActionResultSection(),
        HeapSection(),
    ]
    if extra_sections:
        sections.extend(extra_sections)
    return PromptCompiler(sections=sections)


__all__ = [
    "HeapSection",
    "NodeSection",
    "PreviousActionResultSection",
    "TaskToolContractSection",
    "TurnContextSection",
    "UserIntentSection",
    "create_node_compiler",
]
