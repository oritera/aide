"""Feishu/Lark channel using WebSocket long connection."""

from __future__ import annotations

import asyncio
import json
import re
import threading
import time
from collections import OrderedDict
from typing import Any, TYPE_CHECKING

from loguru import logger

from intent_core.models.event import OutboundKind
from intent_core.runtime.channel import ChannelClosed, ThreadSafeChannel
from intent_claw.channels.base import BaseChannel
from intent_claw.models.types import JsonObject

if TYPE_CHECKING:
    from intent_core.models.event import ClawOutboundEvent
    from intent_claw.channels.config import FeishuConfig
    from intent_claw.ingress.gateway import ExecutionGateway

try:
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import (
        CreateMessageRequest,
        CreateMessageRequestBody,
        CreateMessageReactionRequest,
        CreateMessageReactionRequestBody,
        Emoji,
        P2ImMessageReceiveV1,
    )
    FEISHU_AVAILABLE = True
except ImportError:
    FEISHU_AVAILABLE = False
    lark = None  # type: ignore[assignment]
    Emoji = None  # type: ignore[assignment]

MSG_TYPE_MAP = {"image": "[image]", "audio": "[audio]", "file": "[file]", "sticker": "[sticker]"}


def _json_object(value: object) -> JsonObject:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def _extract_post_text(content_json: JsonObject) -> str:
    """Extract plain text from Feishu post (rich text) message."""
    def _from_lang(lc: JsonObject) -> str | None:
        if not lc:
            return None
        title = str(lc.get("title", "") or "")
        blocks = lc.get("content", [])
        if not isinstance(blocks, list):
            return None
        parts: list[str] = []
        if title:
            parts.append(title)
        for block in blocks:
            if not isinstance(block, list):
                continue
            for el in block:
                item = _json_object(el)
                if not item:
                    continue
                tag = item.get("tag")
                if tag in ("text", "a"):
                    parts.append(str(item.get("text", "")))
                elif tag == "at":
                    parts.append(f"@{item.get('user_name', 'user')}")
        return " ".join(parts).strip() if parts else None

    if "content" in content_json:
        r = _from_lang(content_json)
        if r:
            return r
    for key in ("zh_cn", "en_us", "ja_jp"):
        r = _from_lang(_json_object(content_json.get(key)))
        if r:
            return r
    return ""


class FeishuChannel(BaseChannel):
    """Feishu/Lark channel — WebSocket inbound, interactive card outbound."""

    _TABLE_RE = re.compile(
        r"((?:^[ \t]*\|.+\|[ \t]*\n)(?:^[ \t]*\|[-:\s|]+\|[ \t]*\n)(?:^[ \t]*\|.+\|[ \t]*\n?)+)",
        re.MULTILINE,
    )
    _HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
    _CODE_BLOCK_RE = re.compile(r"(```[\s\S]*?```)", re.MULTILINE)

    def __init__(self, config: FeishuConfig) -> None:
        super().__init__(config)
        self._client: Any = None
        self._ws_client: Any = None
        self._ws_thread: threading.Thread | None = None
        self._dedup: OrderedDict[str, None] = OrderedDict()
        self._inbound: ThreadSafeChannel = ThreadSafeChannel()

    async def start(self, gateway: ExecutionGateway) -> None:
        if not FEISHU_AVAILABLE:
            logger.error("lark-oapi not installed. pip install lark-oapi")
            return
        if not self.config.app_id or not self.config.app_secret:
            logger.error("Feishu app_id/app_secret not configured")
            return

        self._gateway = gateway
        self._running = True

        self._client = lark.Client.builder() \
            .app_id(self.config.app_id) \
            .app_secret(self.config.app_secret) \
            .log_level(lark.LogLevel.INFO) \
            .build()

        handler = lark.EventDispatcherHandler.builder(
            self.config.encrypt_key or "",
            self.config.verification_token or "",
        ).register_p2_im_message_receive_v1(self._on_message_sync).build()

        self._ws_client = lark.ws.Client(
            self.config.app_id, self.config.app_secret,
            event_handler=handler, log_level=lark.LogLevel.INFO,
        )

        def _run_ws():
            while self._running:
                try:
                    self._ws_client.start()
                except Exception as e:
                    logger.warning(f"Feishu WS error: {e}")
                if self._running:
                    time.sleep(5)

        self._ws_thread = threading.Thread(target=_run_ws, daemon=True)
        self._ws_thread.start()
        logger.info("Feishu bot started (WebSocket)")

        while self._running:
            try:
                data = await self._inbound.get()
                await self._on_message(data)
            except ChannelClosed:
                break

    async def stop(self) -> None:
        self._running = False
        self._inbound.close()
        if self._ws_client:
            try:
                self._ws_client.stop()
            except Exception:
                pass

    # ---- reaction helper ----

    async def _add_reaction(self, message_id: str, emoji_type: str = "THUMBSUP") -> None:
        if not self._client or not Emoji:
            return
        def _sync():
            try:
                req = CreateMessageReactionRequest.builder() \
                    .message_id(message_id) \
                    .request_body(
                        CreateMessageReactionRequestBody.builder()
                        .reaction_type(Emoji.builder().emoji_type(emoji_type).build())
                        .build()
                    ).build()
                self._client.im.v1.message_reaction.create(req)
            except Exception as e:
                logger.debug(f"Reaction failed: {e}")
        await asyncio.get_running_loop().run_in_executor(None, _sync)

    @property
    def webhook_path(self) -> str | None:
        return "feishu"

    async def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool:
        if not self.config.verification_token:
            return True
        timestamp = headers.get("x-lark-request-timestamp", "")
        nonce = headers.get("x-lark-request-nonce", "")
        signature = headers.get("x-lark-signature", "")
        if not signature:
            return True  # WebSocket mode
        import hashlib
        content = timestamp + nonce + (self.config.encrypt_key or "") + body.decode("utf-8")
        expected = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return signature == expected

    async def handle_webhook(self, headers: dict[str, str], body: bytes) -> JsonObject:
        data = _json_object(json.loads(body))
        if not data:
            return {"status": "ok"}
        # Handle verification challenge
        if "challenge" in data:
            return {"challenge": data["challenge"]}
        event = _json_object(data.get("event"))
        message = _json_object(event.get("message"))
        sender = _json_object(event.get("sender"))
        content = ""
        if message.get("message_type") == "text":
            message_content = _json_object(json.loads(str(message.get("content", "{}"))))
            content = str(message_content.get("text", ""))
        sender_id = _json_object(sender.get("sender_id")).get("open_id", "webhook")
        session_id = message.get("chat_id", sender_id)
        if content:
            await self._handle_message(
                sender_id=str(sender_id), session_id=str(session_id), content=content,
                metadata={"platform": "feishu", "source": "webhook"},
            )
        return {"status": "ok"}

    # ---- card builder ----

    @staticmethod
    def _parse_md_table(text: str) -> JsonObject | None:
        lines = [l.strip() for l in text.strip().split("\n") if l.strip()]
        if len(lines) < 3:
            return None
        split = lambda l: [c.strip() for c in l.strip("|").split("|")]
        headers = split(lines[0])
        rows = [split(l) for l in lines[2:]]
        cols = [{"tag": "column", "name": f"c{i}", "display_name": h, "width": "auto"}
                for i, h in enumerate(headers)]
        return {
            "tag": "table", "page_size": len(rows) + 1, "columns": cols,
            "rows": [{f"c{i}": r[i] if i < len(r) else "" for i in range(len(headers))} for r in rows],
        }

    def _build_card_elements(self, content: str) -> list[JsonObject]:
        elements: list[JsonObject] = []
        last = 0
        for m in self._TABLE_RE.finditer(content):
            before = content[last:m.start()]
            if before.strip():
                elements.extend(self._split_headings(before))
            elements.append(self._parse_md_table(m.group(1)) or {"tag": "markdown", "content": m.group(1)})
            last = m.end()
        rest = content[last:]
        if rest.strip():
            elements.extend(self._split_headings(rest))
        return elements or [{"tag": "markdown", "content": content}]

    def _split_headings(self, content: str) -> list[JsonObject]:
        protected = content
        code_blocks: list[str] = []
        for m in self._CODE_BLOCK_RE.finditer(content):
            code_blocks.append(m.group(1))
            protected = protected.replace(m.group(1), f"\x00CODE{len(code_blocks)-1}\x00", 1)

        elements: list[JsonObject] = []
        last = 0
        for m in self._HEADING_RE.finditer(protected):
            before = protected[last:m.start()].strip()
            if before:
                elements.append({"tag": "markdown", "content": before})
            elements.append({"tag": "div", "text": {"tag": "lark_md", "content": f"**{m.group(2).strip()}**"}})
            last = m.end()
        rest = protected[last:].strip()
        if rest:
            elements.append({"tag": "markdown", "content": rest})

        for i, cb in enumerate(code_blocks):
            for el in elements:
                if el.get("tag") == "markdown":
                    el["content"] = el["content"].replace(f"\x00CODE{i}\x00", cb)
        return elements or [{"tag": "markdown", "content": content}]

    # ---- send ----

    async def send(self, msg: ClawOutboundEvent) -> None:
        if not self._client:
            return
        # Skip text deltas for IM channels (API rate limits)
        if msg.kind == OutboundKind.TEXT_DELTA:
            return
        try:
            rid_type = "chat_id" if msg.session_id.startswith("oc_") else "open_id"
            card = {"config": {"wide_screen_mode": True}, "elements": self._build_card_elements(msg.content)}
            req = CreateMessageRequest.builder() \
                .receive_id_type(rid_type) \
                .request_body(
                    CreateMessageRequestBody.builder()
                    .receive_id(msg.session_id)
                    .msg_type("interactive")
                    .content(json.dumps(card, ensure_ascii=False))
                    .build()
                ).build()
            resp = self._client.im.v1.message.create(req)
            if not resp.success():
                logger.error(f"Feishu send failed: code={resp.code}, msg={resp.msg}")
        except Exception as e:
            logger.error(f"Error sending Feishu message: {e}")

    # ---- inbound ----

    def _on_message_sync(self, data: P2ImMessageReceiveV1) -> None:
        try:
            self._inbound.put(data)
        except ChannelClosed:
            pass

    async def _on_message(self, data: P2ImMessageReceiveV1) -> None:
        try:
            event = data.event
            message = event.message
            sender = event.sender

            msg_id = message.message_id
            if msg_id in self._dedup:
                return
            self._dedup[msg_id] = None
            while len(self._dedup) > 1000:
                self._dedup.popitem(last=False)

            if sender.sender_type == "bot":
                return

            sender_id = sender.sender_id.open_id if sender.sender_id else "unknown"
            session_id = message.chat_id
            chat_type = message.chat_type
            msg_type = message.message_type

            await self._add_reaction(msg_id, "THUMBSUP")

            if msg_type == "text":
                try:
                    content = json.loads(message.content).get("text", "")
                except json.JSONDecodeError:
                    content = message.content or ""
            elif msg_type == "post":
                try:
                    content = _extract_post_text(json.loads(message.content))
                except (json.JSONDecodeError, TypeError):
                    content = message.content or ""
            else:
                content = MSG_TYPE_MAP.get(msg_type, f"[{msg_type}]")

            if not content:
                return

            reply_to = session_id if chat_type == "group" else sender_id
            await self._handle_message(
                sender_id=sender_id, session_id=reply_to, content=content,
                metadata={"message_id": msg_id, "chat_type": chat_type, "msg_type": msg_type},
            )
        except Exception as e:
            logger.error(f"Error processing Feishu message: {e}")
