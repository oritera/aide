"""Execution graph runtime context and event publishing helpers.

Moved from intent_claw.execution_graph to intent_core to eliminate
the reverse dependency.  Session-id resolution uses the ``RuntimeBridge``
ContextVar (see ``bridge.py``) instead of a global callback.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from datetime import datetime, timezone

from intent_core.models.event import EventRequestContext, ExecutionGraphEvent
from intent_core.models.types import RuntimeMap
from intent_core.runtime.bridge import get_bridge
from intent_core.runtime.control import runtime_control_scope_from_metadata
from intent_core.runtime.event import EventBusLike
from intent_core.runtime.instance_context import (
    apg_context_from_current_instance,
    execution_id_from_current_instance,
    node_id_from_current_instance,
    node_name_from_current_instance,
)

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from intent_core.runtime.context import IntentContext

_current_execution_id: ContextVar[str | None] = ContextVar(
    "claw_execution_graph_execution_id",
    default=None,
)
_current_node_id: ContextVar[str | None] = ContextVar(
    "claw_execution_graph_node_id",
    default=None,
)
_current_node_name: ContextVar[str | None] = ContextVar(
    "claw_execution_graph_node_name",
    default=None,
)
_current_apg_context: ContextVar["IntentContext | None"] = ContextVar(
    "intent_apg_context",
    default=None,
)
_hitl_entity_ids: dict[tuple[str, str, str, str, str], str] = {}

_active_node_contexts: dict[str, "IntentContext"] = {}


def lookup_apg_context(execution_id: str, node_id: str) -> "IntentContext | None":
    """Look up APG context by execution/node key (cross-transport access)."""
    return _active_node_contexts.get(f"{execution_id}:{node_id}")


def get_execution_id() -> str | None:
    execution_id = _current_execution_id.get()
    if execution_id:
        return execution_id
    bridge = get_bridge()
    if bridge is None:
        return execution_id_from_current_instance() or None
    scope = runtime_control_scope_from_metadata(bridge.get_metadata())
    if scope is not None and scope.execution_id:
        return scope.execution_id
    return execution_id_from_current_instance() or None


def get_current_node_id() -> str | None:
    node_id = _current_node_id.get()
    if node_id:
        return node_id
    bridge = get_bridge()
    if bridge is None:
        return node_id_from_current_instance() or None
    scope = runtime_control_scope_from_metadata(bridge.get_metadata())
    if scope is not None and scope.node_id:
        return scope.node_id
    return node_id_from_current_instance() or None


def get_current_node_name() -> str | None:
    node_name = _current_node_name.get()
    if node_name:
        return node_name
    bridge = get_bridge()
    if bridge is None:
        return node_name_from_current_instance() or None
    scope = runtime_control_scope_from_metadata(bridge.get_metadata())
    if scope is not None and scope.node_name:
        return scope.node_name
    return node_name_from_current_instance() or None


def build_hitl_entity_id(
    execution_id: str,
    node_id: str,
    kind: str,
    title: str = "",
    content: str = "",
) -> str:
    normalized_node_id = node_id or "node"
    normalized_kind = kind or "checkpoint"
    key = (
        execution_id,
        normalized_node_id,
        normalized_kind,
        title,
        content,
    )
    existing = _hitl_entity_ids.get(key)
    if existing is not None:
        return existing

    prefix = f"hitl:{execution_id}:{normalized_node_id}:{normalized_kind}:"
    ordinal = 1 + sum(1 for value in _hitl_entity_ids.values() if value.startswith(prefix))
    entity_id = f"{prefix}{ordinal}"
    _hitl_entity_ids[key] = entity_id
    return entity_id


@contextmanager
def activate_execution(execution_id: str) -> Iterator[None]:
    token = _current_execution_id.set(execution_id)
    try:
        yield
    finally:
        _current_execution_id.reset(token)


@contextmanager
def activate_node(
    node_id: str,
    node_name: str,
    *,
    apg_context: "IntentContext | None" = None,
) -> Iterator[None]:
    id_token: Token[str | None] = _current_node_id.set(node_id)
    name_token: Token[str | None] = _current_node_name.set(node_name)
    ctx_token = _current_apg_context.set(apg_context) if apg_context is not None else None

    exec_id = _current_execution_id.get() or ""
    reg_key = f"{exec_id}:{node_id}" if exec_id and node_id else ""
    if reg_key and apg_context is not None:
        _active_node_contexts[reg_key] = apg_context

    try:
        yield
    finally:
        if reg_key and reg_key in _active_node_contexts:
            del _active_node_contexts[reg_key]
        _current_node_id.reset(id_token)
        _current_node_name.reset(name_token)
        if ctx_token is not None:
            _current_apg_context.reset(ctx_token)


def get_apg_context() -> "IntentContext | None":
    """Return the IntentContext for the currently executing node, if any."""
    return _current_apg_context.get() or apg_context_from_current_instance()


def publish_execution_graph_event(
    bus: EventBusLike | None,
    *,
    kind: str,
    phase: str,
    entity_id: str,
    parent_id: str | None = None,
    node_id: str | None = None,
    label: str = "",
    status: str = "",
    data: RuntimeMap | None = None,
    execution_id: str | None = None,
    request_context: "EventRequestContext | None" = None,
) -> None:
    """Publish an ExecutionGraphEvent with the current telemetry snapshot.

    ``execution_id`` normally resolves via ``get_execution_id()``. Callers
    that run outside the publisher task (e.g. EventBus subscribers, which
    run in a dispatch task without the caller's ContextVars) can pass an
    explicit ``execution_id`` snapshot captured at publish time.

    ``request_context`` likewise bypasses the implicit ContextVar binding
    done by :class:`ContextAwareEventBus`: the subscriber-task publish
    has no Claw request context set, so the Recorder would drop the
    event. Pass the snapshot carried on the triggering internal event.
    """
    if execution_id is None:
        execution_id = get_execution_id()
    if execution_id is None or bus is None:
        return

    session_id = ""
    bridge = get_bridge()
    if bridge is not None:
        try:
            session_id = bridge.get_session_id()
        except Exception:
            pass  # suppress: telemetry must never disrupt execution

    bus.publish(
        ExecutionGraphEvent(
            execution_id=execution_id,
            session_id=session_id,
            timestamp=datetime.now(timezone.utc).isoformat(),
            event_name=f"{kind}.{phase}",
            kind=kind,
            phase=phase,
            entity_id=entity_id,
            parent_id=parent_id,
            node_id=node_id,
            label=label,
            status=status,
            data=data or {},
        )
        if request_context is None
        else _bound(
            ExecutionGraphEvent(
                execution_id=execution_id,
                session_id=session_id,
                timestamp=datetime.now(timezone.utc).isoformat(),
                event_name=f"{kind}.{phase}",
                kind=kind,
                phase=phase,
                entity_id=entity_id,
                parent_id=parent_id,
                node_id=node_id,
                label=label,
                status=status,
                data=data or {},
            ),
            request_context,
        )
    )


def _bound(event: "ExecutionGraphEvent", request_context: "EventRequestContext") -> "ExecutionGraphEvent":
    """Attach request_context to a freshly-constructed event."""
    event.bind_request_context(request_context)
    return event


__all__ = [
    "activate_execution",
    "activate_node",
    "build_hitl_entity_id",
    "get_current_node_id",
    "get_current_node_name",
    "get_execution_id",
    "publish_execution_graph_event",
]
