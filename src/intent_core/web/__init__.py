"""
WebSocket event bridge for real-time APG event streaming.

Exports:
    EventWebSocketBridge - EventBus to WebSocket adapter
    serialize_event - EventRecord-compatible JSON serializer
"""

from intent_core.web.bridge import EventWebSocketBridge
from intent_core.web.protocol import serialize_event

__all__ = ["EventWebSocketBridge", "serialize_event"]

