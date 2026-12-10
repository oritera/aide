"""Unified request-scoped context for the Claw agent loop.

``RequestContext`` bundles all per-request state into a single typed model,
replacing the 6 scattered ContextVars that were previously set individually
in ``_run_with_request_context()``.

Workspace-level context (workspace path, project root, manager, schedulers,
event bus) remains in ``tools.context.WorkspaceContext``.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar

from intent_claw.models.runtime import RequestContext
from intent_core.models.event import EventRequestContext
from intent_core.runtime.event import EventBus, EventHandler, InputChannel


_current_request: ContextVar[RequestContext | None] = ContextVar(
    "claw_request", default=None,
)


def get_request_context() -> RequestContext:
    """Return the active request context or raise."""
    ctx = _current_request.get()
    if ctx is None:
        raise RuntimeError("No request context")
    return ctx


def current_request_context() -> RequestContext | None:
    """Return the active request context, if any."""
    return _current_request.get()


class ContextAwareEventBus:
    """EventBus proxy that captures RequestContext at publish-time.

    Inherits the ``RecordingEventBus`` responsibility of binding a
    ``EventRequestContext`` snapshot onto every event and exposing it via
    ``pop_context()`` for the recorder. ``ClawOutboundEvent.metadata`` is
    enriched with execution metadata (task_id, workspace, ...) for downstream
    channel consumers.
    """

    def __init__(self, real_bus: EventBus) -> None:
        self._real = real_bus
        # Product context is side-band state shared by every workspace proxy
        # over this bus; protobuf events remain untouched.
        contexts = getattr(real_bus, "_request_context_by_event", None)
        if contexts is None:
            contexts = {}
            setattr(real_bus, "_request_context_by_event", contexts)
        self._event_context: dict[int, EventRequestContext] = contexts

    @staticmethod
    def _active_request_context() -> RequestContext | None:
        try:
            from intent_claw.tools.context import _get_ws_context

            tool_ctx = _get_ws_context()
        except Exception:
            tool_ctx = None
        return tool_ctx.request if tool_ctx is not None else _current_request.get()

    def publish(self, event: object, *, detached: bool = False) -> None:
        ctx = self._active_request_context()
        if ctx is not None:
            event_context = ctx.bind_event(event)
            self._event_context[id(event)] = event_context
        self._real.publish(event, detached=detached)

    @property
    def input_channel(self) -> InputChannel | None:
        return self._real.input_channel

    def create_input_channel(self, maxsize: int = 100) -> InputChannel:
        return self._real.create_input_channel(maxsize=maxsize)

    async def flush(self, timeout: float = 5.0, poll_interval: float = 0.01) -> None:
        await self._real.flush(timeout=timeout, poll_interval=poll_interval)

    def subscribe(self, event_type: type[object], handler: EventHandler) -> None:
        self._real.subscribe(event_type, handler)

    def unsubscribe(self, event_type: type[object], handler: EventHandler) -> None:
        self._real.unsubscribe(event_type, handler)

    def listen(self, *event_types: type[object]) -> Callable[[EventHandler], EventHandler]:
        return self._real.listen(*event_types)

    def subscribe_all(self, callback: EventHandler) -> None:
        self._real.subscribe_all(callback)

    def unsubscribe_all(self, callback: EventHandler) -> None:
        self._real.unsubscribe_all(callback)

    async def shutdown(self) -> None:
        await self._real.shutdown()

    def context_for(self, event: object) -> EventRequestContext | None:
        """Return captured product context without consuming it."""
        return self._event_context.get(id(event))

    def pop_context(self, event: object) -> EventRequestContext | None:
        """Pop and return the RequestContext captured at publish-time."""
        return self._event_context.pop(id(event), None)
