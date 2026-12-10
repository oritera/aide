"""CLI channel: prompt_toolkit REPL."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from intent_core.models.event import OutboundKind
from intent_claw.channels.base import BaseChannel

if TYPE_CHECKING:
    from intent_core.models.event import ClawOutboundEvent
    from intent_claw.ingress.gateway import ExecutionGateway


class CLIChannel(BaseChannel):
    def __init__(self) -> None:
        from intent_claw.models.ingress import SourceConfig
        super().__init__(SourceConfig(name="cli"))

    async def start(self, gateway: ExecutionGateway) -> None:
        self._gateway = gateway
        self._running = True
        loop = asyncio.get_event_loop()

        print("aide claw v0.1.0 | Type /quit to exit, /new to reset.\n")

        while self._running:
            try:
                text = await loop.run_in_executor(None, lambda: input("You> ").strip())
            except (EOFError, KeyboardInterrupt):
                break
            if not text:
                continue
            if text in ("/quit", "/exit"):
                break
            await self._handle_message(sender_id="user", session_id="cli", content=text)

    async def stop(self) -> None:
        self._running = False

    async def send(self, msg: ClawOutboundEvent) -> None:
        if msg.kind == OutboundKind.TEXT_DELTA:
            print(msg.content, end="", flush=True)
        elif msg.kind == OutboundKind.NODE_RESULT:
            node_id = msg.metadata.get("node_id", "?")
            print(f"\n  [{node_id}] {msg.content[:200]}", flush=True)
        else:
            print(f"\nAssistant> {msg.content}\n")
