"""
EventBus -> WebSocket bridge.

Subscribes to EventBus via subscribe_all(), broadcasts JSON to all
connected WebSocket clients. Maintains a bounded history buffer for
late-joining clients.
"""

import asyncio
import json
import logging
from collections import deque
from typing import Any

from intent_core.models.event import UserInputEvent
from intent_core.web.protocol import serialize_event

logger = logging.getLogger(__name__)


class EventWebSocketBridge:
    """Bridges EventBus events to WebSocket clients."""

    def __init__(self, event_bus: Any, max_history: int = 500) -> None:
        self._event_bus = event_bus
        self._clients: set[Any] = set()
        self._history: deque[str] = deque(maxlen=max_history)
        # Subscribe to all events
        self._event_bus.subscribe_all(self._handle_event)

    async def _handle_event(self, event: Any) -> None:
        """Serialize event and broadcast to all connected clients."""
        try:
            message = serialize_event(event)
        except Exception:
            logger.exception("Failed to serialize event: %s", type(event).__name__)
            return

        self._history.append(message)
        await self._broadcast(message)

    async def _broadcast(self, message: str) -> None:
        """Send message to all connected WebSocket clients."""
        if not self._clients:
            return
        disconnected = []
        for ws in list(self._clients):
            try:
                await ws.send_text(message)
            except Exception:
                disconnected.append(ws)
        for ws in disconnected:
            self._clients.discard(ws)

    async def broadcast_raw(self, message: str) -> None:
        """Broadcast an already serialized event payload."""
        self._history.append(message)
        await self._broadcast(message)

    async def register(self, websocket: Any) -> None:
        """Register a new WebSocket client and replay history."""
        self._clients.add(websocket)
        # Snapshot history to avoid "deque mutated during iteration"
        snapshot = list(self._history)
        for message in snapshot:
            try:
                await websocket.send_text(message)
            except Exception:
                self._clients.discard(websocket)
                return

    def unregister(self, websocket: Any) -> None:
        """Remove a WebSocket client."""
        self._clients.discard(websocket)

    async def handle_client_message(self, raw: str) -> None:
        """Handle an incoming message from a WebSocket client."""
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("Ignoring non-JSON WebSocket message")
            return

        msg_type = data.get("type")
        if msg_type == "user_input":
            content = data.get("content", "")
            if not content:
                return
            event = UserInputEvent(content=content, source="web")
            channel = self._event_bus.input_channel
            if channel is None:
                logger.debug("Ignoring user_input without an active input channel")
                return
            channel.submit(event)
            self._event_bus.publish(event, detached=True)
        else:
            logger.debug("Ignoring unknown client message type: %s", msg_type)
