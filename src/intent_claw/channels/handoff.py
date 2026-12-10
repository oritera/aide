"""Handoff receiver channel — polls workspace IOA messages and delivers handoffs."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import httpx
from loguru import logger

from intent_claw.channels.base import BaseChannel
from intent_claw.ioa.models import Message
from intent_claw.ioa.task_identity import resolve_task_from_ioa_node
from intent_claw.models.handoff import Handoff, HandoffDelivery
from intent_claw.models.ioa_context import IOARequestContext

if TYPE_CHECKING:
    from intent_core.models.event import ClawOutboundEvent
    from intent_claw.channels.config import HandoffConfig
    from intent_claw.ingress.gateway import ExecutionGateway


class HandoffChannel(BaseChannel):
    """Handoff receiver — polls the workspace IOA message space.

    When a handoff message arrives, it is formatted as readable text and
    injected through the standard chat delivery path (``_handle_message``
    → ``ExecutionGateway.submit_input``). The AI sees it as a normal user
    message.
    """

    def __init__(self, config: "HandoffConfig") -> None:
        super().__init__(config)
        self._ioa_client = None
        self._poll_interval: float = config.poll_interval
        self._last_seen_id: str | None = config.cursor or None
        self._workspace_space_id: str | None = None
        self._cursor_space_id: str = config.cursor_space_id
        self._workspace: str = "default"

    async def start(self, gateway: "ExecutionGateway") -> None:
        from intent_claw.ioa.client import IOAClient

        await super().start(gateway)
        self._running = True

        url = self._resolve_ioa_url()
        if not url:
            logger.warning("Handoff channel: no IOA URL configured, skipping")
            return

        from intent_claw.ioa.task_identity import (
            ensure_workspace_handoff_ioa_node,
            handoff_ioa_node_name,
        )

        access_key = self._resolve_ioa_access_key()
        self._workspace = self._owner_workspace or "default"
        node_name = handoff_ioa_node_name(self._workspace)
        node_id, token = await ensure_workspace_handoff_ioa_node(
            url,
            access_key,
            self._workspace,
            meta={"node_name": node_name},
        )
        self._ioa_client = IOAClient(
            url,
            node_id=node_id,
            token=token,
            access_key=access_key or None,
        )
        await self._join_workspace_space()
        logger.info(
            "Handoff channel started: node={} space={} workspace={} poll={}s",
            node_name, self._workspace_space_id, self._workspace, self._poll_interval,
        )

        while self._running:
            try:
                await self._poll_inbox()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Handoff poll error")
            await asyncio.sleep(self._poll_interval)

    async def stop(self) -> None:
        self._running = False
        if self._ioa_client is not None:
            await self._ioa_client.close()
            self._ioa_client = None
        self._workspace_space_id = None

    async def send(self, msg: "ClawOutboundEvent") -> None:
        pass

    async def _poll_inbox(self) -> None:
        if self._ioa_client is None:
            return
        if not self._workspace_space_id:
            await self._join_workspace_space()
        try:
            messages = await self._ioa_client.read(
                self._workspace_space_id,
                after=self._last_seen_id,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 404:
                raise
            logger.warning(
                "Handoff IOA cursor/space is stale; rejoining workspace={} space={}",
                self._workspace,
                self._workspace_space_id,
            )
            self._workspace_space_id = None
            await self._join_workspace_space()
            return
        for message in messages:
            if (message.content_type or message.content.get("type")) != "handoff":
                self._set_cursor(message.id)
                continue
            delivery = self._delivery_from_message(message)
            text = self._format_handoff(delivery.content)
            await self._deliver_handoff(
                sender_task_id=delivery.sender_task_id,
                content=text,
                target_task_id=delivery.target_task_id,
                reply_to_message_id=delivery.reply_to_message_id,
            )
            self._set_cursor(message.id)

    def _delivery_from_message(self, message: Message) -> HandoffDelivery:
        sender_task = resolve_task_from_ioa_node(message.sender)
        if sender_task is None:
            raise RuntimeError(f"handoff sender has no Aide task binding: {message.sender}")
        return HandoffDelivery(
            content=Handoff.model_validate(message.content),
            sender_task_id=sender_task.task_id,
            target_task_id=self._resolve_target_task_id(message),
            reply_to_message_id=message.id,
        )

    def _resolve_target_task_id(self, message: Message) -> str:
        """Resolve the single target task from IOA refs.nodes."""
        if self._ioa_client is None or not self._ioa_client.node_id:
            raise RuntimeError("handoff receiver IOA node is not initialized")
        receiver_node_id = self._ioa_client.node_id
        target_node_ids = [
            node_id for node_id in message.refs.nodes if node_id != receiver_node_id
        ]
        if not target_node_ids:
            raise RuntimeError(
                f"handoff message {message.id!r} has no target task node in refs.nodes"
            )
        if len(target_node_ids) != 1:
            raise RuntimeError(
                f"handoff message {message.id!r} must target exactly one task node"
            )
        record = resolve_task_from_ioa_node(target_node_ids[0])
        if record is None:
            raise RuntimeError(
                f"handoff target node has no Aide task binding: {target_node_ids[0]}"
            )
        return record.task_id

    async def _deliver_handoff(
        self,
        sender_task_id: str,
        content: str,
        target_task_id: str,
        reply_to_message_id: str,
    ) -> None:
        """Deliver a single handoff message to its explicit target task."""
        if not self._gateway:
            logger.warning("Handoff channel: gateway not set, dropping message")
            return

        from intent_claw.models.execution import ExecutionRequest

        request = ExecutionRequest(
            source=self.name,
            channel=self.name,
            session_id=f"handoff:{sender_task_id}:{target_task_id}",
            content=content,
            publish_outbound=True,
            task_id=target_task_id,
            ioa=IOARequestContext(reply_to_message_id=reply_to_message_id),
            metadata={
                "sender_id": sender_task_id,
                "platform": "handoff",
            },
        )
        deliver_kwargs: dict[str, str] = {}
        if self._owner_workspace:
            deliver_kwargs["workspace"] = self._owner_workspace
        await self._gateway.submit_input(request, wait=False, **deliver_kwargs)

    async def _join_workspace_space(self) -> None:
        if self._ioa_client is None:
            return
        from intent_claw.ioa.runtime import ensure_workspace_ioa_space

        self._workspace = self._owner_workspace or self._workspace or "default"
        space = await ensure_workspace_ioa_space(self._ioa_client, self._workspace)
        self._workspace_space_id = space.id
        if self._cursor_space_id != space.id:
            await self._bootstrap_cursor(space.id)

    async def _bootstrap_cursor(self, space_id: str) -> None:
        """Initialize a workspace message space cursor at its current tail.

        IOA spaces are durable history, while the channel is an event consumer.
        Without a stored cursor, starting the channel from the beginning would
        replay every historical handoff into live task routes.
        """
        if self._ioa_client is None:
            return
        messages = await self._ioa_client.read(space_id, all=True)
        last_id = messages[-1].id if messages else ""
        self._set_cursor(last_id, space_id=space_id)

    def _set_cursor(self, message_id: str, *, space_id: str | None = None) -> None:
        current_space_id = space_id or self._workspace_space_id or ""
        self._last_seen_id = message_id or None
        self._cursor_space_id = current_space_id
        self._persist_cursor(message_id, current_space_id)

    def _persist_cursor(self, message_id: str, space_id: str) -> None:
        if self._gateway is None or not self._owner_workspace:
            return
        mgr = self._gateway.workspace_manager
        channel_name = self._logical_channel_name()
        config = mgr.get_workspace_channel_config(self._owner_workspace, channel_name)
        if config is None:
            return
        if config.get("cursor") == message_id and config.get("cursor_space_id") == space_id:
            return
        updated = dict(config)
        updated["cursor"] = message_id
        updated["cursor_space_id"] = space_id
        mgr.put_workspace_channel_config(self._owner_workspace, channel_name, updated)

    def _logical_channel_name(self) -> str:
        name = str(self.config.name or self.config.type or "").strip()
        prefix = f"{self._owner_workspace}:"
        if self._owner_workspace and name.startswith(prefix):
            return name[len(prefix):] or self.config.type
        return name or self.config.type

    @staticmethod
    def _format_handoff(content: Handoff) -> str:
        """Format an IOA inbox message wrapped in a top-level <handoff> tag."""
        lines: list[str] = [content.title or "(untitled)"]
        if content.message:
            lines.append(content.message)
        return "<handoff>\n" + "\n".join(lines) + "\n</handoff>"

    def _resolve_ioa_url(self) -> str:
        from intent_claw.ioa.runtime import ioa_base_url_from_config, resolve_ioa_base_url

        url = resolve_ioa_base_url()
        if url:
            return url
        config = self._workspace_config()
        return ioa_base_url_from_config(config) if config is not None else ""

    def _resolve_ioa_access_key(self) -> str:
        from intent_claw.ioa.runtime import ioa_access_key_from_config, resolve_ioa_access_key

        access_key = resolve_ioa_access_key()
        if access_key:
            return access_key
        config = self._workspace_config()
        return ioa_access_key_from_config(config) if config is not None else ""

    def _workspace_config(self):
        if self._gateway is None:
            return None
        return self._gateway.workspace_manager.config
