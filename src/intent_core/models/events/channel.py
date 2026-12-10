from __future__ import annotations

from enum import Enum

from pydantic import Field

from intent_core.models.events._base import BaseEvent
from intent_core.models.events.input import InputEvent
from intent_core.models.types import RuntimeMap

__all__ = [
    "OutboundKind",
    "ClawInboundEvent",
    "ClawOutboundEvent",
]


class OutboundKind(str, Enum):
    """Kind of outbound event for channel rendering."""
    FINAL = "final"              # 完整回复（默认）
    NODE_RESULT = "node_result"  # APG 节点中间结果
    TEXT_DELTA = "text_delta"    # 流式文本片段（CLI 用）
    HUMAN_INPUT_REQUEST = "human_input_request"  # HITL 请求（等待人类回复）


class ClawInboundEvent(InputEvent):
    """Inbound message from a channel (CLI, Telegram, etc.)."""
    channel: str = Field(..., description="Channel name")
    sender_id: str = Field(default="user", description="Sender identifier")
    session_id: str = Field(default="default", description="Session identifier")
    content: str = Field(..., description="Message content")
    media: list[str] = Field(default_factory=list, description="Media attachments")
    metadata: RuntimeMap = Field(default_factory=dict, description="Platform-specific metadata")


class ClawOutboundEvent(BaseEvent):
    """Outbound response to a channel."""
    channel: str = Field(..., description="Target channel name")
    session_id: str = Field(default="default", description="Session identifier")
    content: str = Field(..., description="Response content")
    media: list[str] = Field(default_factory=list, description="Media attachments")
    kind: OutboundKind = Field(default=OutboundKind.FINAL, description="Outbound event kind")
    metadata: RuntimeMap = Field(default_factory=dict, description="Extra metadata")
