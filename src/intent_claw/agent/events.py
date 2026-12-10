"""EventBridge — bridges MTP tool hooks and streaming events to the runtime EventBus."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar
from weakref import WeakKeyDictionary
from intent_core.aop.event_pb2 import Event as AOPEvent

from intent_core.models.event import (
    ClawOutboundEvent,
    OutboundKind,
)
from intent_core.models.types import RuntimeMap
from intent_claw.agent.parsing import mtp_tool_complete_event, mtp_tool_start_event
from intent_claw.execution_graph import get_current_node_id, publish_execution_graph_event
from intent_claw.hooks.dispatcher import HookDispatcher
from intent_claw.models.hooks import HookEvent

if TYPE_CHECKING:
    from intent_claw.context import ContextAwareEventBus
    from intent_core.runtime.event import EventBus
    from mtp.runtime.hook_payloads import MtpToolCallAfterPayload, MtpToolCallPayload


@dataclass(slots=True)
class _StreamingBinding:
    handler: Callable[[AOPEvent], None]
    refs: int = 1


class EventBridge:
    """Bridges MTP tool hook events and streaming text into the runtime EventBus."""

    _streaming_bindings: ClassVar[WeakKeyDictionary[object, _StreamingBinding]] = WeakKeyDictionary()

    def __init__(self) -> None:
        self._streaming_handler: Callable[[AOPEvent], None] | None = None

    def bind_mtp_tools(self, hooks: HookDispatcher, context_bus_fn: Callable[[], "ContextAwareEventBus | None"], event_bus_fn: Callable[[], "EventBus | None"]) -> None:
        """Register hook handlers that forward MTP tool events to the event bus."""

        @hooks.on(HookEvent.BEFORE_MTP_TOOL_CALL)
        def _on_start(_event: str, payload: RuntimeMap) -> None:
            bus = context_bus_fn() or event_bus_fn()
            if bus is None:
                return
            p: MtpToolCallPayload = payload  # type: ignore[assignment]
            bus.publish(mtp_tool_start_event(p))
            call_id = p["call_id"]
            parent_call_id = p["parent_call_id"]
            parent_id = parent_call_id if parent_call_id else get_current_node_id()
            tool_name = p["qualified_name"] or p["tool_name"] or "tool"
            publish_execution_graph_event(
                bus,
                kind="tool",
                phase="started",
                entity_id=call_id,
                parent_id=parent_id,
                node_id=get_current_node_id(),
                label=tool_name,
                status="running",
                data={
                    "call_id": call_id,
                    "parent_call_id": parent_call_id or "",
                    "call_depth": p["call_depth"],
                    "namespace": p["namespace"],
                    "toolset": p["toolset"],
                    "tool_name": p["tool_name"],
                    "qualified_name": p["qualified_name"],
                    "infra_type": p["infra_type"],
                    "cwd": p.get("cwd", ""),
                    "args": p["args"],
                    "kwargs": p["kwargs"],
                },
            )

        @hooks.on(HookEvent.AFTER_MTP_TOOL_CALL)
        def _on_complete(_event: str, payload: RuntimeMap) -> None:
            bus = context_bus_fn() or event_bus_fn()
            if bus is None:
                return
            p: MtpToolCallAfterPayload = payload  # type: ignore[assignment]
            bus.publish(mtp_tool_complete_event(p))
            call_id = p["call_id"]
            parent_call_id = p["parent_call_id"]
            parent_id = parent_call_id if parent_call_id else get_current_node_id()
            tool_name = p["qualified_name"] or p["tool_name"] or "tool"
            error = p["error"]
            publish_execution_graph_event(
                bus,
                kind="tool",
                phase="completed",
                entity_id=call_id,
                parent_id=parent_id,
                node_id=get_current_node_id(),
                label=tool_name,
                status="error" if error else "completed",
                data={
                    "call_id": call_id,
                    "parent_call_id": parent_call_id or "",
                    "call_depth": p["call_depth"],
                    "namespace": p["namespace"],
                    "toolset": p["toolset"],
                    "tool_name": p["tool_name"],
                    "qualified_name": p["qualified_name"],
                    "infra_type": p["infra_type"],
                    "cwd": p.get("cwd", ""),
                    "args": p["args"],
                    "kwargs": p["kwargs"],
                    "result": p.get("result"),
                    "duration_ms": p["duration_ms"],
                    "error": error,
                },
            )

    def bind_streaming(self, event_bus: "EventBus", context_bus: "ContextAwareEventBus") -> None:
        """Install streaming bridge: native AOP text → channel text delta.

        Idempotent per-bus: multiple AgentLoops can share one EventBus without
        installing duplicate subscribers, and the bridge remains active until
        the last bound AgentLoop unbinds.
        """
        if self._streaming_handler is not None:
            return

        binding = self._streaming_bindings.get(event_bus)
        if binding is not None:
            binding.refs += 1
            self._streaming_handler = binding.handler
            return

        def _on_text_delta(ev: AOPEvent) -> None:
            if ev.WhichOneof("payload") != "message_delta" or ev.message_delta.WhichOneof("value") != "text":
                return
            context = context_bus.context_for(ev)
            outbound = ClawOutboundEvent(
                channel=context.channel if context is not None else "",
                session_id=context.session_id if context is not None else ev.session_id,
                content=ev.message_delta.text,
                kind=OutboundKind.TEXT_DELTA,
            )
            event_bus.publish(outbound)

        event_bus.subscribe(AOPEvent, _on_text_delta)
        self._streaming_handler = _on_text_delta
        self._streaming_bindings[event_bus] = _StreamingBinding(handler=_on_text_delta)

    def unbind_streaming(self, event_bus: "EventBus") -> None:
        """Remove the streaming handler from the event bus."""
        if self._streaming_handler is None:
            return

        binding = self._streaming_bindings.get(event_bus)
        if binding is None:
            event_bus.unsubscribe(AOPEvent, self._streaming_handler)
            self._streaming_handler = None
            return

        binding.refs -= 1
        if binding.refs <= 0:
            event_bus.unsubscribe(AOPEvent, binding.handler)
            del self._streaming_bindings[event_bus]
        self._streaming_handler = None
