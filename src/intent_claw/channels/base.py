"""Base channel ABC."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, TYPE_CHECKING

from loguru import logger

from intent_claw.models.binding import BindingMeta
from intent_claw.models.execution import ExecutionRequest
from intent_claw.models.execution import strip_execution_metadata
from intent_claw.models.ingress import SourceConfig
from intent_claw.models.ioa_context import IOARequestContext
from intent_claw.models.types import JsonObject

if TYPE_CHECKING:
    from intent_core.models.event import ClawOutboundEvent
    from intent_claw.ingress.gateway import ExecutionGateway


class BaseChannel(ABC):
    """All channels inherit from this. Provides ExecutionGateway-based delivery."""

    config: SourceConfig

    @property
    def name(self) -> str:
        return self.config.name

    def __init__(self, config: SourceConfig) -> None:
        self.config = config
        self._allow_from = set(config.allow_from)
        self._gateway: ExecutionGateway | None = None
        self._running = False
        self._owner_workspace = ""

    async def start(self, gateway: ExecutionGateway) -> None:
        """Start the channel with an ExecutionGateway for routing messages."""
        self._gateway = gateway

    def set_owner_workspace(self, workspace: str) -> None:
        """Bind this channel instance to a specific workspace."""
        self._owner_workspace = str(workspace or "").strip()

    @abstractmethod
    async def stop(self) -> None: ...

    @abstractmethod
    async def send(self, msg: ClawOutboundEvent) -> None: ...

    @staticmethod
    def append_metadata_footer(content: str, metadata: dict) -> str:
        """Append execution context as a compact footer to outbound content."""
        parts: list[str] = []
        if metadata.get("task_name"):
            parts.append(f"task: {metadata['task_name']}")
        if metadata.get("workspace_name"):
            parts.append(f"ws: {metadata['workspace_name']}")
        if metadata.get("session_id"):
            parts.append(f"session: {metadata['session_id']}")
        if not parts:
            return content
        footer = " | ".join(parts)
        return f"{content}\n\n---\n> {footer}"

    def is_allowed(self, sender_id: str) -> bool:
        if not self._allow_from:
            return True
        sender_str = str(sender_id)
        if sender_str in self._allow_from:
            return True
        # Support "id|username" format for Telegram-style allowlists
        if "|" in sender_str:
            for part in sender_str.split("|"):
                if part and part in self._allow_from:
                    return True
        return False

    @property
    def webhook_path(self) -> str | None:
        """Return the webhook sub-path for this channel, or None if no webhook support."""
        return None

    async def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool:
        """Verify webhook signature. Default: no verification (accept all)."""
        return True

    async def handle_webhook(self, headers: dict[str, str], body: bytes) -> JsonObject:
        """Handle an incoming webhook request. Return response dict."""
        return {"error": "Webhook not supported for this channel"}

    async def _handle_message(
        self,
        sender_id: str,
        session_id: str,
        content: str,
        media: list[str] | None = None,
        metadata: JsonObject | None = None,
        binding: BindingMeta | None = None,
        ioa: IOARequestContext | None = None,
        **kwargs: Any,
    ) -> None:
        """Check permissions and route via ExecutionGateway."""
        if not self.is_allowed(sender_id):
            logger.warning(f"Access denied for {sender_id} on {self.name}")
            return
        if not self._gateway:
            logger.warning(f"Gateway not set on {self.name}")
            return

        request = ExecutionRequest(
            source=self.name,
            channel=self.name,
            session_id=str(session_id),
            content=content,
            publish_outbound=True,
            binding=binding or BindingMeta(),
            ioa=ioa or IOARequestContext(),
            metadata=strip_execution_metadata({
                "sender_id": str(sender_id),
                "media": media or [],
                **(metadata or {}),
                **kwargs,
            }),
        )
        deliver_kwargs: dict[str, str] = {}
        if self._owner_workspace:
            deliver_kwargs["workspace"] = self._owner_workspace
        await self._gateway.submit_input(request, wait=False, **deliver_kwargs)
