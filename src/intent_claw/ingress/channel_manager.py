"""ChannelManager — start/stop/dispatch across channels, using ExecutionGateway."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

log = logging.getLogger(__name__)
_INTERNAL_ONLY_CHANNELS = {"task", "spawn"}

if TYPE_CHECKING:
    from intent_core.models.event import ClawOutboundEvent
    from intent_core.runtime.event import EventBus
    from intent_claw.channels.base import BaseChannel
    from intent_claw.ingress.gateway import ExecutionGateway


class ChannelManager:
    def __init__(self, event_bus: EventBus, gateway: ExecutionGateway) -> None:
        self.event_bus = event_bus
        self._gateway = gateway
        self._channels: dict[str, BaseChannel] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def add(self, name: str, channel: BaseChannel) -> None:
        self._channels[name] = channel

    def remove(self, name: str) -> BaseChannel | None:
        return self._channels.pop(name, None)

    def get(self, name: str) -> BaseChannel | None:
        return self._channels.get(name)

    @property
    def channels(self) -> dict[str, BaseChannel]:
        return self._channels

    def is_running(self, name: str) -> bool:
        """Return True if the named channel has an active task or marked runtime."""
        task = self._tasks.get(name)
        if task is not None and not task.done():
            return True
        channel = self._channels.get(name)
        return bool(channel is not None and getattr(channel, "_running", False))

    # ── Lifecycle ────────────────────────────────────────────────────

    async def start_all(self) -> None:
        from intent_core.models.event import ClawOutboundEvent

        # Subscribe to outbound events → route to correct channel
        self.event_bus.subscribe(ClawOutboundEvent, self._on_outbound)

        # Start each channel as a concurrent task
        for name, ch in self._channels.items():
            task = asyncio.create_task(ch.start(self._gateway))
            task.set_name(f"channel:{name}")
            self._tasks[name] = task

        # Wait for all channel tasks (they run until stopped)
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    async def stop_all(self) -> None:
        from intent_core.models.event import ClawOutboundEvent

        self.event_bus.unsubscribe(ClawOutboundEvent, self._on_outbound)
        for ch in self._channels.values():
            await ch.stop()
        tasks = list(self._tasks.values())
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    async def start_channel(self, name: str) -> None:
        """Start a single channel by name."""
        ch = self._channels.get(name)
        if ch is None:
            raise ValueError(f"Channel '{name}' not registered")
        if name in self._tasks and not self._tasks[name].done():
            return  # already running

        current_loop = asyncio.get_running_loop()

        task = asyncio.create_task(ch.start(self._gateway))
        task.set_name(f"channel:{name}")
        self._tasks[name] = task

    async def stop_channel(self, name: str) -> None:
        """Stop a single channel by name."""
        ch = self._channels.get(name)
        if ch is None:
            raise ValueError(f"Channel '{name}' not registered")
        await ch.stop()
        task = self._tasks.pop(name, None)
        if task and not task.done():
            task.cancel()

    async def restart_channel(self, name: str, channel: BaseChannel | None = None) -> None:
        """Stop and restart a channel, optionally replacing the instance."""
        await self.stop_channel(name)
        if channel is not None:
            self._channels[name] = channel
        await self.start_channel(name)

    # ── Outbound routing ─────────────────────────────────────────────

    async def _on_outbound(self, event: object) -> None:
        """Route outbound events to the correct channel.

        Declared as async so the EventBus processor calls it directly
        on the event loop, eliminating the need for run_coroutine_threadsafe.
        """
        from intent_core.models.event import ClawOutboundEvent, OutboundKind
        if not isinstance(event, ClawOutboundEvent):
            return
        # Append execution metadata footer for FINAL messages
        if event.kind == OutboundKind.FINAL:
            log.info("Outbound metadata: %s", dict(event.metadata) if event.metadata else "EMPTY")
            if event.metadata:
                from intent_claw.channels.base import BaseChannel
                event.content = BaseChannel.append_metadata_footer(event.content, event.metadata)
        ch = self._channels.get(event.channel)
        if ch:
            task = asyncio.create_task(ch.send(event))
            task.add_done_callback(lambda t: (
                log.warning("Outbound to %r failed: %s", event.channel, t.exception())
                if not t.cancelled() and t.exception() else None
            ))
        else:
            if event.channel in _INTERNAL_ONLY_CHANNELS:
                log.debug("Skipping external channel dispatch for internal channel %r", event.channel)
                return
            log.warning("No channel %r registered", event.channel)
