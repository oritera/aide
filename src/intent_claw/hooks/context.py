"""Typed accessor for node-scoped ContextVars visible to hook bodies.

Hooks registered via :class:`HookDispatcher` run inside the same asyncio
context as the triggering tool invocation, so ContextVars set by the node
runtime (``_current_apg_context``) and the workspace/tool activation
(``_current_ws_context``) are naturally accessible via ``ContextVar.get()``.

This module wraps those lookups in a single typed snapshot so hook
authors import one thing (``current_hook_context``) instead of reaching
into private ``_current_*`` variables scattered across ``intent_claw``
and ``intent_core``. It is the **only** module that imports those
privates.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from intent_claw.tools.context import _get_ws_context
from intent_core.runtime.telemetry import _current_apg_context

if TYPE_CHECKING:
    from intent_claw.context import ContextAwareEventBus
    from intent_claw.models.runtime import RequestContext
    from intent_claw.tools.context import ToolContext
    from intent_core.runtime.context import IntentContext
    from intent_core.runtime.event import EventBus


@dataclass(frozen=True)
class HookContext:
    """Snapshot of node-scoped ContextVars visible to a hook body."""

    request: "RequestContext | None"
    apg_context: "IntentContext | None"
    workspace: "ToolContext | None"
    event_bus: "EventBus | ContextAwareEventBus | None"


def current_hook_context() -> HookContext:
    """Return the ContextVar snapshot visible to the current hook frame."""
    workspace = _get_ws_context()
    return HookContext(
        request=workspace.request if workspace is not None else None,
        apg_context=_current_apg_context.get(),
        workspace=workspace,
        event_bus=workspace.event_bus if workspace is not None else None,
    )


__all__ = ["HookContext", "current_hook_context"]
