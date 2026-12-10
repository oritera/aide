"""Session identity — canonical session ID computation.

Single source of truth for all session ID / conversation key logic.
Consolidates functions previously scattered across task/executor.py,
models/execution.py, and workspace/manager.py.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import TYPE_CHECKING
from uuid import uuid4

from intent_core.models.event import BaseEvent

from intent_claw.models.task import TaskRecord

if TYPE_CHECKING:
    from intent_claw.context import ContextAwareEventBus

log = logging.getLogger(__name__)

# Reserved name for an explicitly defined default task.
DEFAULT_TASK_NAME = "__default__"


def resolve_task_session_id(
    task: TaskRecord,
    *,
    ingress_session_id: str = "",
) -> str:
    """Compute raw session_id based on task's session_mode.

    Modes:
      - "persistent": fixed ID (task name)
      - "rolling": date-based (<name>:<YYYY-MM-DD>)
      - "new" (default): unique per invocation (<name>:<uuid8>)
        or reuse the ingress lineage when provided (<name>:<ingress_session_id>)
    """
    if task.session_id_override:
        return task.session_id_override

    name = task.name
    mode = task.session_mode
    ingress = ingress_session_id.strip()
    if mode == "persistent":
        return name
    if mode == "rolling":
        return f"{name}:{date.today().isoformat()}"
    if ingress:
        return f"{name}:{ingress}"
    # "new" — unique per invocation
    return f"{name}:{uuid4().hex[:8]}"


def session_id_from_context() -> str:
    """Return the canonical session_id from the active RequestContext.

    Returns empty string when no RequestContext is set.
    """
    try:
        from intent_claw.context import get_request_context

        ctx = get_request_context()
        return ctx.session_id
    except RuntimeError:
        return ""


def resolve_event_session_id(
    event: BaseEvent,
    *,
    context_bus: ContextAwareEventBus | None = None,
) -> str:
    """Resolve the persisted session_id from an event's typed request context.

    Three-tier fallback:
      1. event.request_context (set by ContextAwareEventBus.publish)
      2. context_bus.pop_context(event) (captured snapshot)
      3. ContextVar _current_request (active RequestContext)

    Returns empty string when no context is available.
    """
    ctx = event.request_context
    if ctx is not None:
        return ctx.session_id

    if context_bus is not None:
        ctx = context_bus.pop_context(event)
        if ctx is not None:
            return ctx.session_id
        return ""

    # Fallback: read from active RequestContext ContextVar
    try:
        from intent_claw.context import get_request_context

        return get_request_context().session_id
    except RuntimeError:
        return ""
