"""Telegram channel using python-telegram-bot (long polling)."""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING

from loguru import logger

from intent_core.models.event import OutboundKind
from intent_claw.channels.base import BaseChannel
from intent_claw.models.types import JsonObject

if TYPE_CHECKING:
    from telegram import Update, User
    from telegram.ext import ContextTypes
    from intent_core.models.event import ClawOutboundEvent
    from intent_claw.channels.config import TelegramConfig
    from intent_claw.ingress.gateway import ExecutionGateway


def _markdown_to_telegram_html(text: str) -> str:
    """Convert markdown to Telegram-safe HTML."""
    if not text:
        return ""
    # Protect code blocks
    code_blocks: list[str] = []
    def _save_cb(m: re.Match) -> str:
        code_blocks.append(m.group(1))
        return f"\x00CB{len(code_blocks) - 1}\x00"
    text = re.sub(r'```[\w]*\n?([\s\S]*?)```', _save_cb, text)

    # Protect inline code
    inline_codes: list[str] = []
    def _save_ic(m: re.Match) -> str:
        inline_codes.append(m.group(1))
        return f"\x00IC{len(inline_codes) - 1}\x00"
    text = re.sub(r'`([^`]+)`', _save_ic, text)

    text = re.sub(r'^#{1,6}\s+(.+)$', r'\1', text, flags=re.MULTILINE)
    text = re.sub(r'^>\s*(.*)$', r'\1', text, flags=re.MULTILINE)
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'<a href="\2">\1</a>', text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text)
    text = re.sub(r'__(.+?)__', r'<b>\1</b>', text)
    text = re.sub(r'(?<![a-zA-Z0-9])_([^_]+)_(?![a-zA-Z0-9])', r'<i>\1</i>', text)
    text = re.sub(r'~~(.+?)~~', r'<s>\1</s>', text)
    text = re.sub(r'^[-*]\s+', '• ', text, flags=re.MULTILINE)

    for i, code in enumerate(inline_codes):
        esc = code.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        text = text.replace(f"\x00IC{i}\x00", f"<code>{esc}</code>")
    for i, code in enumerate(code_blocks):
        esc = code.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        text = text.replace(f"\x00CB{i}\x00", f"<pre><code>{esc}</code></pre>")
    return text


def _split_message(content: str, max_len: int = 4000) -> list[str]:
    if len(content) <= max_len:
        return [content]
    chunks: list[str] = []
    while content:
        if len(content) <= max_len:
            chunks.append(content)
            break
        cut = content[:max_len]
        pos = cut.rfind('\n')
        if pos == -1:
            pos = cut.rfind(' ')
        if pos == -1:
            pos = max_len
        chunks.append(content[:pos])
        content = content[pos:].lstrip()
    return chunks


class TelegramChannel(BaseChannel):
    """Telegram channel — long polling, markdown→HTML, typing indicator."""

    def __init__(self, config: TelegramConfig) -> None:
        super().__init__(config)
        self._app = None
        self._typing_tasks: dict[str, asyncio.Task] = {}

    @property
    def webhook_path(self) -> str | None:
        return "telegram"

    async def verify_webhook(self, headers: dict[str, str], body: bytes) -> bool:
        secret = headers.get("x-telegram-bot-api-secret-token", "")
        if not secret:
            return True  # Polling mode
        expected = self.config.webhook_secret
        if not expected:
            return True
        import hmac
        return hmac.compare_digest(secret, expected)

    async def handle_webhook(self, headers: dict[str, str], body: bytes) -> JsonObject:
        import json

        data = json.loads(body)
        if not isinstance(data, dict):
            return {"status": "ok"}
        message = data.get("message", {})
        if not isinstance(message, dict):
            message = {}
        text = message.get("text", "")
        user = message.get("from", {})
        if not isinstance(user, dict):
            user = {}
        chat = message.get("chat", {})
        if not isinstance(chat, dict):
            chat = {}
        sender_id = str(user.get("id", "webhook"))
        session_id = str(chat.get("id", sender_id))
        if text:
            await self._handle_message(
                sender_id=sender_id, session_id=session_id, content=text,
                metadata={"platform": "telegram", "source": "webhook"},
            )
        return {"status": "ok"}

    async def start(self, gateway: ExecutionGateway) -> None:
        from telegram import BotCommand, Update
        from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes
        from telegram.request import HTTPXRequest

        self._gateway = gateway
        self._running = True

        req = HTTPXRequest(connection_pool_size=16, pool_timeout=5.0, connect_timeout=30.0, read_timeout=30.0)
        builder = Application.builder().token(self.config.token).request(req).get_updates_request(req)
        if self.config.proxy:
            builder = builder.proxy(self.config.proxy).get_updates_proxy(self.config.proxy)
        self._app = builder.build()

        self._app.add_error_handler(self._on_error)
        self._app.add_handler(CommandHandler("start", self._on_start))
        self._app.add_handler(CommandHandler("new", self._forward_command))
        self._app.add_handler(CommandHandler("help", self._forward_command))
        self._app.add_handler(
            MessageHandler(
                (filters.TEXT | filters.PHOTO | filters.VOICE | filters.AUDIO | filters.Document.ALL)
                & ~filters.COMMAND,
                self._on_message,
            )
        )

        logger.info("Starting Telegram bot (polling)...")
        await self._app.initialize()
        await self._app.start()

        bot_info = await self._app.bot.get_me()
        logger.info(f"Telegram bot @{bot_info.username} connected")
        try:
            await self._app.bot.set_my_commands([
                BotCommand("start", "Start the bot"),
                BotCommand("new", "Start a new conversation"),
                BotCommand("help", "Show available commands"),
            ])
        except Exception as e:
            logger.warning(f"Failed to register bot commands: {e}")

        await self._app.updater.start_polling(allowed_updates=["message"], drop_pending_updates=True)
        while self._running:
            await asyncio.sleep(1)

    async def stop(self) -> None:
        self._running = False
        for cid in list(self._typing_tasks):
            self._stop_typing(cid)
        if self._app:
            await self._app.updater.stop()
            await self._app.stop()
            await self._app.shutdown()
            self._app = None

    # ---- send ----

    @staticmethod
    def _get_media_type(path: str) -> str:
        ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
        if ext in ("jpg", "jpeg", "png", "gif", "webp"):
            return "photo"
        if ext == "ogg":
            return "voice"
        if ext in ("mp3", "m4a", "wav", "aac"):
            return "audio"
        return "document"

    async def send(self, msg: ClawOutboundEvent) -> None:
        if not self._app:
            return
        # Skip text deltas for IM channels (API rate limits)
        if msg.kind == OutboundKind.TEXT_DELTA:
            return
        self._stop_typing(msg.session_id)
        try:
            chat_id = int(msg.session_id)
        except ValueError:
            logger.error(f"Invalid chat_id: {msg.session_id}")
            return

        for media_path in (msg.media or []):
            try:
                mt = self._get_media_type(media_path)
                sender = {
                    "photo": self._app.bot.send_photo,
                    "voice": self._app.bot.send_voice,
                    "audio": self._app.bot.send_audio,
                }.get(mt, self._app.bot.send_document)
                param = "photo" if mt == "photo" else mt if mt in ("voice", "audio") else "document"
                with open(media_path, 'rb') as f:
                    await sender(chat_id=chat_id, **{param: f})
            except Exception as e:
                logger.error(f"Failed to send media {media_path}: {e}")

        if msg.content and msg.content != "[empty message]":
            for chunk in _split_message(msg.content):
                try:
                    await self._app.bot.send_message(
                        chat_id=chat_id, text=_markdown_to_telegram_html(chunk), parse_mode="HTML",
                    )
                except Exception:
                    try:
                        await self._app.bot.send_message(chat_id=chat_id, text=chunk)
                    except Exception as e2:
                        logger.error(f"Error sending Telegram message: {e2}")

    # ---- inbound handlers ----

    @staticmethod
    def _sender_id(user: User) -> str:
        sid = str(user.id)
        return f"{sid}|{user.username}" if user.username else sid

    async def _on_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.effective_user:
            return
        await update.message.reply_text(
            f"Hi {update.effective_user.first_name}! Send me a message.\nType /help for commands."
        )

    async def _forward_command(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.effective_user:
            return
        await self._handle_message(
            sender_id=self._sender_id(update.effective_user),
            session_id=str(update.message.chat_id),
            content=update.message.text,
        )

    async def _on_message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not update.message or not update.effective_user:
            return
        message = update.message
        user = update.effective_user
        sender_id = self._sender_id(user)

        content_parts: list[str] = []
        media_paths: list[str] = []

        if message.text:
            content_parts.append(message.text)
        if message.caption:
            content_parts.append(message.caption)

        media_file = None
        media_type = None
        if message.photo:
            media_file, media_type = message.photo[-1], "image"
        elif message.voice:
            media_file, media_type = message.voice, "voice"
        elif message.audio:
            media_file, media_type = message.audio, "audio"
        elif message.document:
            media_file, media_type = message.document, "file"

        if media_file and self._app:
            try:
                tg_file = await self._app.bot.get_file(media_file.file_id)
                ext = self._get_extension(media_type, getattr(media_file, 'mime_type', None))
                from pathlib import Path
                media_dir = Path.home() / ".aide" / "media"
                media_dir.mkdir(parents=True, exist_ok=True)
                fp = media_dir / f"{media_file.file_id[:16]}{ext}"
                await tg_file.download_to_drive(str(fp))
                media_paths.append(str(fp))
                content_parts.append(f"[{media_type}: {fp}]")
            except Exception as e:
                logger.error(f"Failed to download media: {e}")
                content_parts.append(f"[{media_type}: download failed]")

        content = "\n".join(content_parts) if content_parts else "[empty message]"
        session_id = str(message.chat_id)
        self._start_typing(session_id)

        await self._handle_message(
            sender_id=sender_id, session_id=session_id, content=content,
            media=media_paths,
            metadata={
                "message_id": message.message_id,
                "user_id": user.id,
                "username": user.username,
                "first_name": user.first_name,
                "is_group": message.chat.type != "private",
            },
        )

    # ---- typing indicator ----

    def _start_typing(self, session_id: str) -> None:
        self._stop_typing(session_id)
        self._typing_tasks[session_id] = asyncio.create_task(self._typing_loop(session_id))

    def _stop_typing(self, session_id: str) -> None:
        task = self._typing_tasks.pop(session_id, None)
        if task and not task.done():
            task.cancel()

    async def _typing_loop(self, session_id: str) -> None:
        try:
            while self._app:
                await self._app.bot.send_chat_action(chat_id=int(session_id), action="typing")
                await asyncio.sleep(4)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    async def _on_error(self, update: Update | None, context: ContextTypes.DEFAULT_TYPE) -> None:
        logger.error(f"Telegram error: {context.error}")

    @staticmethod
    def _get_extension(media_type: str | None, mime_type: str | None) -> str:
        if mime_type:
            ext_map = {
                "image/jpeg": ".jpg", "image/png": ".png", "image/gif": ".gif",
                "audio/ogg": ".ogg", "audio/mpeg": ".mp3", "audio/mp4": ".m4a",
            }
            if mime_type in ext_map:
                return ext_map[mime_type]
        type_map = {"image": ".jpg", "voice": ".ogg", "audio": ".mp3", "file": ""}
        return type_map.get(media_type or "", "")
