"""Subagent guidance — dynamic role listing for the subagent_guidance.md template.

The guidance prompt is a Jinja2 template at resources/prompts/subagent_guidance.md.
This module provides the dynamic {{ roles_section }} variable and the
build_subagent_guidance() entry point used by SubagentGuidanceSection.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def build_subagent_guidance(workspace_name: str) -> str:
    """Render the subagent guidance prompt with dynamic role listing.

    Called by SubagentGuidanceSection at prompt compile time.
    """
    from intent_claw.agent.resources import render_prompt

    roles_section = _build_roles_section(workspace_name)
    return render_prompt(
        "subagent_guidance",
        roles_section=roles_section,
    )


def _build_roles_section(workspace_name: str) -> str:
    """Read enabled tasks from TaskStore and format as role listing."""
    try:
        from intent_claw.task.store import TaskStore

        store = TaskStore()
        tasks = store.list_by_workspace(workspace_name)

        lines: list[str] = []
        for t in tasks:
            if not t.enabled:
                continue
            if t.name == "__default__":
                lines.append(
                    f"- (default): {t.description or 'General-purpose task'}"
                    f" (max_steps: {t.max_steps or 'unlimited'})"
                )
            else:
                desc = t.description or t.name
                steps = f", max_steps: {t.max_steps}" if t.max_steps else ""
                lines.append(f"- **{t.name}**: {desc}{steps}")

        if not lines:
            return "No roles configured. Sub-agents use the default task configuration."
        return "\n".join(lines)

    except Exception as e:
        log.debug("Failed to build roles section: %s", e)
        return "Role listing unavailable. Sub-agents use the default task configuration."
