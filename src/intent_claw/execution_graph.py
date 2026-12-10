"""Execution graph helpers — re-exported from intent_core.runtime.telemetry.

This module provides a ``create_runtime_bridge()`` factory that produces
a ``RuntimeBridge`` reading from the current tool context. The bridge is
activated per-request in the agent loop (see ``loop.py``).
"""

from intent_core.models.types import RuntimeMap
from intent_core.runtime.bridge import RuntimeBridge
from intent_core.runtime.telemetry import (  # noqa: F401
    activate_execution,
    activate_node,
    build_hitl_entity_id,
    get_current_node_id,
    get_current_node_name,
    get_execution_id,
    publish_execution_graph_event,
)


def _resolve_session_id() -> str:
    """Resolve session_id from the current tool context."""
    from intent_claw.tools.context import get_channel, get_session_id

    channel = get_channel() or ""
    session = get_session_id() or ""
    if channel and session:
        return f"{channel}:{session}"
    return session


def _resolve_request_metadata() -> RuntimeMap:
    """Return the live request metadata from ToolContext."""
    from intent_claw.tools.context import get_metadata

    return get_metadata()


def create_runtime_bridge() -> RuntimeBridge:
    """Create a RuntimeBridge that reads from the current ToolContext.

    Called once per request in the agent loop; the returned bridge is
    activated via ``set_bridge()`` for the duration of the request.
    """
    return RuntimeBridge(
        get_session_id=_resolve_session_id,
        get_metadata=_resolve_request_metadata,
    )


__all__ = [
    "activate_execution",
    "activate_node",
    "build_hitl_entity_id",
    "create_runtime_bridge",
    "get_current_node_id",
    "get_current_node_name",
    "get_execution_id",
    "publish_execution_graph_event",
]
