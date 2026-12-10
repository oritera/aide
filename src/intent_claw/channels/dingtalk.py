"""DingTalk channel using Stream Mode.

Supports both private (1-to-1) and group chat conversations.
- Private: outbound via ``oToMessages/batchSend``
- Group:   outbound via ``robot/groupMessages/send``

The ``conversation_type`` is tracked per session_id so that ``send()``
automatically picks the correct API.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import platform
from urllib.parse import quote_plus
from typing import Any, TYPE_CHECKING

import httpx
import requests
from loguru import logger

from intent_core.models.event import OutboundKind
from intent_claw.channels.base import BaseChannel
from intent_claw.models.types import JsonObject

if TYPE_CHECKING:
    from intent_core.models.event import ClawOutboundEvent
    from intent_claw.channels.config import DingTalkConfig
    from intent_claw.ingress.gateway import ExecutionGateway

try:
    import websockets
    from dingtalk_stream import (
        DingTalkStreamClient,
        Credential,
        CallbackHandler,
        CallbackMessage,
        AckMessage,
    )
    from dingtalk_stream.chatbot import ChatbotMessage
    from dingtalk_stream.version import VERSION_STRING

    DINGTALK_AVAILABLE = True
except ImportError:
    DINGTALK_AVAILABLE = False
    CallbackHandler = object  # type: ignore[assignment,misc]
    CallbackMessage = None  # type: ignore[assignment,misc]
    AckMessage = None  # type: ignore[assignment,misc]
    ChatbotMessage = None  # type: ignore[assignment,misc]


if DINGTALK_AVAILABLE:
    # The upstream SDK logs several network failures as plain strings, which
    # drops the traceback and obscures the real failure path during restarts.
    class _StacktraceDingTalkStreamClient(DingTalkStreamClient):
        async def start(self) -> None:
            self.pre_start()

            while True:
                try:
                    connection = self.open_connection()

                    if not connection:
                        self.logger.error("open connection failed")
                        await asyncio.sleep(10)
                        continue

                    self.logger.info("endpoint is %s", connection)
                    uri = f'{connection["endpoint"]}?ticket={quote_plus(connection["ticket"])}'
                    async with websockets.connect(uri) as websocket:
                        self.websocket = websocket
                        asyncio.create_task(self.keepalive(websocket))
                        async for raw_message in websocket:
                            json_message = json.loads(raw_message)
                            asyncio.create_task(self.background_task(json_message))
                except KeyboardInterrupt:
                    break
                except asyncio.exceptions.CancelledError:
                    raise
                except websockets.exceptions.ConnectionClosedError as exc:
                    self.logger.warning(
                        "[start] websocket connection lost (%s), reconnecting in 10s ...",
                        exc,
                    )
                    await asyncio.sleep(10)
                    continue
                except Exception:
                    await asyncio.sleep(3)
                    self.logger.exception("unknown exception")
                    continue

        async def background_task(self, json_message: dict[str, Any]) -> None:
            try:
                route_result = await self.route_message(json_message)
                if route_result == DingTalkStreamClient.TAG_DISCONNECT and self.websocket is not None:
                    await self.websocket.close()
            except Exception:
                self.logger.exception("error processing message")

        def open_connection(self) -> dict[str, Any] | None:
            self.logger.info("open connection, url=%s", DingTalkStreamClient.OPEN_CONNECTION_API)
            request_headers = {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": (
                    "DingTalkStream/1.0 SDK/%s Python/%s "
                    "(+https://github.com/open-dingtalk/dingtalk-stream-sdk-python)"
                ) % (VERSION_STRING, platform.python_version()),
            }
            topics = []
            if self._is_event_required:
                topics.append({"type": "EVENT", "topic": "*"})
            for topic in self.callback_handler_map.keys():
                topics.append({"type": "CALLBACK", "topic": topic})
            request_body = json.dumps(
                {
                    "clientId": self.credential.client_id,
                    "clientSecret": self.credential.client_secret,
                    "subscriptions": topics,
                    "ua": f"dingtalk-sdk-python/v{VERSION_STRING}-union",
                    "localIp": self.get_host_ip(),
                }
            ).encode("utf-8")

            response_text = ""
            try:
                response = requests.post(
                    DingTalkStreamClient.OPEN_CONNECTION_API,
                    headers=request_headers,
                    data=request_body,
                )
                response_text = response.text
                response.raise_for_status()
            except Exception:
                self.logger.exception("open connection failed, response.text=%s", response_text)
                return None
            return response.json()


class _Handler(CallbackHandler):
    """Stream SDK callback — forwards messages to the channel."""

    def __init__(self, channel: DingTalkChannel) -> None:
        super().__init__()
        self.channel = channel

    async def process(self, message: CallbackMessage) -> tuple[int, str]:
        try:
            msg = ChatbotMessage.from_dict(message.data)
            content = ""
            if msg.text:
                content = msg.text.content.strip()
            if not content:
                content = message.data.get("text", {}).get("content", "").strip()
            if not content:
                return AckMessage.STATUS_OK, "OK"

            sender_id = msg.sender_staff_id or msg.sender_id
            sender_name = msg.sender_nick or "Unknown"
            conv_type = msg.conversation_type  # "1" = private, "2" = group
            conv_id = msg.conversation_id

            logger.info(
                "DingTalk msg from {} ({}) [{}]: {}",
                sender_name, sender_id,
                "group" if conv_type == "2" else "private",
                content,
            )

            task = asyncio.create_task(
                self.channel._on_message(
                    content, sender_id, sender_name,
                    conversation_type=conv_type,
                    conversation_id=conv_id,
                )
            )
            self.channel._background_tasks.add(task)
            task.add_done_callback(self.channel._finalize_background_task)
            return AckMessage.STATUS_OK, "OK"
        except Exception:
            logger.exception("Error processing DingTalk message")
            return AckMessage.STATUS_OK, "Error"


class DingTalkChannel(BaseChannel):
    """DingTalk channel — Stream SDK inbound, HTTP API outbound.

    Tracks ``conversation_type`` per session_id so that ``send()`` routes
    to the correct DingTalk API (private vs group).
    """

    def __init__(self, config: DingTalkConfig) -> None:
        super().__init__(config)
        self._client: Any = None
        self._http: httpx.AsyncClient | None = None
        self._access_token: str | None = None
        self._token_expiry: float = 0
        self._background_tasks: set[asyncio.Task] = set()
        # session_id → {"type": "1"|"2", "conversation_id": ..., "sender_id": ...}
        self._chat_context: dict[str, dict[str, str]] = {}

    def _finalize_background_task(self, task: asyncio.Task) -> None:
        self._background_tasks.discard(task)
        if task.cancelled():
            return
        try:
            task.result()
        except Exception:
            logger.exception("Unhandled DingTalk background task failure")

    async def start(self, gateway: ExecutionGateway) -> None:
        if not DINGTALK_AVAILABLE:
            logger.error("dingtalk-stream not installed. pip install dingtalk-stream")
            return
        if not self.config.client_id or not self.config.client_secret:
            logger.error("DingTalk client_id/client_secret not configured")
            return

        self._gateway = gateway
        self._running = True
        self._http = httpx.AsyncClient()

        credential = Credential(self.config.client_id, self.config.client_secret)
        self._client = _StacktraceDingTalkStreamClient(credential)
        self._client.register_callback_handler(ChatbotMessage.TOPIC, _Handler(self))

        logger.info("DingTalk bot started (stream mode)")
        try:
            while self._running:
                try:
                    await self._client.start()
                except asyncio.CancelledError:
                    if self._running:
                        raise
                    break
                except Exception:
                    if self._running:
                        logger.exception("DingTalk stream error")
                if self._running:
                    await asyncio.sleep(5)
        except asyncio.CancelledError:
            if self._running:
                raise

    async def stop(self) -> None:
        self._running = False
        websocket = getattr(self._client, "websocket", None) if self._client is not None else None
        if websocket is not None:
            with contextlib.suppress(Exception):
                await websocket.close()
        if self._http:
            await self._http.aclose()
            self._http = None
        tasks = list(self._background_tasks)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()

    async def _get_access_token(self) -> str | None:
        if self._access_token and time.time() < self._token_expiry:
            return self._access_token
        if not self._http:
            return None
        try:
            resp = await self._http.post(
                "https://api.dingtalk.com/v1.0/oauth2/accessToken",
                json={"appKey": self.config.client_id, "appSecret": self.config.client_secret},
            )
            resp.raise_for_status()
            data = resp.json()
            self._access_token = data.get("accessToken")
            self._token_expiry = time.time() + int(data.get("expireIn", 7200)) - 60
            return self._access_token
        except Exception:
            logger.exception("Failed to get DingTalk access token")
            return None

    # ── Send (auto-dispatch private / group) ──────────────────────────

    async def send(self, msg: ClawOutboundEvent) -> None:
        if msg.kind == OutboundKind.TEXT_DELTA:
            return
        token = await self._get_access_token()
        if not token or not self._http:
            return

        ctx = self._chat_context.get(msg.session_id, {})
        conv_type = ctx.get("type", "1")

        if conv_type == "2":
            await self._send_group(token, msg.content, ctx)
        else:
            await self._send_private(token, msg.content, msg.session_id)

    async def _send_private(self, token: str, content: str, session_id: str) -> None:
        """Send a private (1-to-1) message via oToMessages/batchSend."""
        data = {
            "robotCode": self.config.client_id,
            "userIds": [session_id],
            "msgKey": "sampleMarkdown",
            "msgParam": json.dumps({"text": content, "title": "Reply"}),
        }
        try:
            resp = await self._http.post(
                "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend",
                json=data,
                headers={"x-acs-dingtalk-access-token": token},
            )
            if resp.status_code != 200:
                logger.error(f"DingTalk private send failed: {resp.text}")
        except Exception:
            logger.exception("Error sending DingTalk private message")

    async def _send_group(
        self, token: str, content: str, ctx: dict[str, str],
    ) -> None:
        """Send a group message via robot/groupMessages/send."""
        conv_id = ctx.get("conversation_id", "")
        data = {
            "robotCode": self.config.client_id,
            "openConversationId": conv_id,
            "msgKey": "sampleMarkdown",
            "msgParam": json.dumps({"text": content, "title": "Reply"}),
        }
        try:
            resp = await self._http.post(
                "https://api.dingtalk.com/v1.0/robot/groupMessages/send",
                json=data,
                headers={"x-acs-dingtalk-access-token": token},
            )
            if resp.status_code != 200:
                logger.error(f"DingTalk group send failed: {resp.text}")
            else:
                logger.debug(f"DingTalk group send OK: {conv_id}")
        except Exception:
            logger.exception("Error sending DingTalk group message")

    # ── Webhook ───────────────────────────────────────────────────────

    @property
    def webhook_path(self) -> str | None:
        return "dingtalk"

    async def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool:
        timestamp = headers.get("timestamp", "")
        sign = headers.get("sign", "")
        if not timestamp or not sign:
            return True
        import hmac
        import hashlib
        import base64
        string_to_sign = f"{timestamp}\n{self.config.client_secret}"
        expected = base64.b64encode(
            hmac.new(
                self.config.client_secret.encode(),
                string_to_sign.encode(),
                hashlib.sha256,
            ).digest()
        ).decode()
        return hmac.compare_digest(sign, expected)

    async def handle_webhook(self, headers: dict[str, str], body: bytes) -> JsonObject:
        data = json.loads(body)
        if not isinstance(data, dict):
            return {"status": "ok"}
        text_payload = data.get("text", {})
        if not isinstance(text_payload, dict):
            text_payload = {}
        content = str(text_payload.get("content", "")).strip()
        sender_id = data.get("senderStaffId", data.get("senderId", "webhook"))
        if content:
            from intent_claw.models.binding import BindingMeta

            await self._handle_message(
                sender_id=sender_id, session_id=sender_id, content=content,
                metadata={
                    "platform": "dingtalk",
                    "source": "webhook",
                    "sender_id": sender_id,
                    "is_group": False,
                },
                binding=BindingMeta(context_scope="direct", binding_required=False),
            )
        return {"status": "ok"}

    # ── Inbound helper ────────────────────────────────────────────────

    async def _on_message(
        self,
        content: str,
        sender_id: str,
        sender_name: str,
        *,
        conversation_type: str = "1",
        conversation_id: str = "",
    ) -> None:
        is_group = conversation_type == "2"
        session_id = conversation_id if is_group else sender_id

        self._chat_context[session_id] = {
            "type": conversation_type,
            "conversation_id": conversation_id,
            "sender_id": sender_id,
        }

        try:
            from intent_claw.models.binding import BindingMeta

            await self._handle_message(
                sender_id=sender_id,
                session_id=session_id,
                content=str(content),
                metadata={
                    "sender_name": sender_name,
                    "sender_id": sender_id,
                    "platform": "dingtalk",
                    "is_group": is_group,
                    "conversation_type": conversation_type,
                    "conversation_id": conversation_id,
                },
                binding=BindingMeta(
                    context_scope="shared" if is_group else "direct",
                    binding_required=is_group,
                ),
            )
        except Exception:
            logger.exception(
                "Failed to deliver DingTalk message: session_id={} sender_id={} is_group={}",
                session_id,
                sender_id,
                is_group,
            )
            raise
