from __future__ import annotations

from typing import ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer

from intent_core.models.events._base import AgentEvent, MessageKind
from intent_core.models.types import RawToolArguments, RuntimeMap, TokenUsage, ToolArguments

__all__ = [
    "MessagePart",
    "ModelMessageEvent",
    "ModelRequestEvent",
    "ModelResponseEvent",
    "PartEvent",
    "SystemPromptPartEvent",
    "UserPromptPartEvent",
    "TextPartEvent",
    "ThinkingPartEvent",
    "ToolCallPartEvent",
    "ToolReturnPartEvent",
    "ConversationTurnStartEvent",
    "MessageStartEvent",
    "ModelResponseCompleteEvent",
    "ConversationTurnCompleteEvent",
]


def _json_safe_value(value: object) -> object:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(key): _json_safe_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe_value(item) for item in value]
    return repr(value)


# 消息/Part 数据模型
class MessagePart(BaseModel):
    """Message part data aligned with pydantic-ai."""
    model_config = ConfigDict(extra="ignore")
    part_kind: str = Field(..., description="Part kind aligned with pydantic-ai")
    content: object = Field(default=None, description="Part content")
    tool_name: str | None = Field(None, description="Tool name for tool parts")
    tool_call_id: str | None = Field(None, description="Tool call ID for tool parts")
    args: RawToolArguments | None = Field(None, description="Tool args for tool-call parts")
    id: str | None = Field(None, description="Optional part identifier")
    metadata: object | None = Field(None, description="Optional metadata")
    provider_name: str | None = Field(None, description="Provider name for file parts")



class ModelMessageEvent(AgentEvent):
    """Base class for message-level events."""
    turn_id: str = Field(..., description="本轮次的唯一ID")
    agent_name: str = Field(..., description="Agent 名称")
    message_index: int = Field(..., description="本轮次中的消息索引")
    message_kind: MessageKind = Field(..., description="Message kind")
    parts: list[MessagePart] = Field(default_factory=list, description="消息部分列表")
    timestamp: str = Field(..., description="时间戳")


class ModelRequestEvent(ModelMessageEvent):
    """模型请求消息事件"""
    message_kind: MessageKind = Field(default=MessageKind.REQUEST)
    instructions: str | None = Field(None, description="模型指令信息")


class ModelResponseEvent(ModelMessageEvent):
    """模型响应消息事件"""
    message_kind: MessageKind = Field(default=MessageKind.RESPONSE)
    usage: TokenUsage | None = Field(None, description="Token 使用统计")
    model_name: str | None = Field(None, description="模型名称")
    provider_name: str | None = Field(None, description="Provider 名称")
    provider_details: RuntimeMap | None = Field(None, description="Provider 细节信息")
    provider_response_id: str | None = Field(None, description="Provider 响应 ID")
    finish_reason: str | None = Field(None, description="Finish reason")

# 基本 Part 事件类型
class PartEvent(AgentEvent):
    """Base class for part-level events."""
    turn_id: str = Field(..., description="本轮次的唯一ID")
    agent_name: str = Field(..., description="Agent 名称")
    message_index: int = Field(..., description="本轮次中的消息索引")
    message_kind: MessageKind = Field(..., description="Message kind")
    part_kind: str = Field(..., description="Part kind aligned with pydantic-ai")
    timestamp: str = Field(..., description="时间戳")


class SystemPromptPartEvent(PartEvent):
    """系统提示词事件"""
    durable: ClassVar[bool] = False
    message_kind: MessageKind = Field(default=MessageKind.REQUEST)
    part_kind: Literal["system-prompt"] = Field(default="system-prompt")
    content: str = Field(..., description="系统提示词内容")


class UserPromptPartEvent(PartEvent):
    """用户提示词事件"""
    durable: ClassVar[bool] = False
    message_kind: MessageKind = Field(default=MessageKind.REQUEST)
    part_kind: Literal["user-prompt"] = Field(default="user-prompt")
    content: str = Field(..., description="用户提示词内容")


class TextPartEvent(PartEvent):
    """文本响应事件"""
    durable: ClassVar[bool] = False
    message_kind: MessageKind = Field(default=MessageKind.RESPONSE)
    part_kind: Literal["text"] = Field(default="text")
    content: str = Field(..., description="文本内容")


class ThinkingPartEvent(PartEvent):
    """思考过程事件"""
    durable: ClassVar[bool] = False
    message_kind: MessageKind = Field(default=MessageKind.RESPONSE)
    part_kind: Literal["thinking"] = Field(default="thinking")
    content: str = Field(..., description="思考内容")


class ToolCallPartEvent(PartEvent):
    """工具调用事件"""
    durable: ClassVar[bool] = False
    message_kind: MessageKind = Field(default=MessageKind.RESPONSE)
    part_kind: Literal["tool-call"] = Field(default="tool-call")
    tool_name: str = Field(..., description="工具名称")
    args: ToolArguments = Field(default_factory=dict, description="工具参数")
    tool_call_id: str = Field(..., description="工具调用ID")


class ToolReturnPartEvent(PartEvent):
    """工具返回结果事件"""
    durable: ClassVar[bool] = False
    message_kind: MessageKind = Field(default=MessageKind.REQUEST)
    part_kind: Literal["tool-return"] = Field(default="tool-return")
    tool_name: str = Field(..., description="工具名称")
    content: object = Field(..., description="工具返回内容")
    tool_call_id: str = Field(..., description="工具调用ID")
    is_error: bool = Field(default=False, description="工具调用是否失败")

    @field_serializer("content", when_used="json")
    def _serialize_content(self, value: object) -> object:
        return _json_safe_value(value)


class ConversationTurnStartEvent(AgentEvent):
    """对话轮次开始 - 当 Agent 开始处理请求时发布

    设计说明：
    - 包含本轮次的初始请求信息
    - turn_id 用于关联本轮次的所有后续 message 事件
    """
    turn_id: str = Field(..., description="本轮次的唯一ID")
    agent_name: str = Field(..., description="Agent 名称")
    user_prompt: str = Field(..., description="用户提示词")
    system_prompt: str | None = Field(None, description="系统提示词")
    timestamp: str = Field(..., description="时间戳")


class MessageStartEvent(AgentEvent):
    """消息开始事件 - 实时标记一个新消息的开始"""
    durable: ClassVar[bool] = False
    turn_id: str = Field(..., description="本轮次的唯一ID")
    agent_name: str = Field(..., description="Agent 名称")
    message_index: int = Field(..., description="本轮次中的消息索引")
    message_kind: MessageKind = Field(..., description="Message kind")
    timestamp: str = Field(..., description="时间戳")


class ModelResponseCompleteEvent(AgentEvent):
    """模型响应完成事件 - 标记一次完整的模型响应结束

    在所有响应 Part（TextPart, ToolCallPart）发布后发布此事件
    """
    durable: ClassVar[bool] = False
    turn_id: str = Field(..., description="本轮次的唯一ID")
    agent_name: str = Field(..., description="Agent 名称")
    message_index: int = Field(..., description="本轮次中的消息索引")
    usage: TokenUsage | None = Field(None, description="Token 使用统计")
    model_name: str | None = Field(None, description="模型名称")
    timestamp: str = Field(..., description="时间戳")


class ConversationTurnCompleteEvent(AgentEvent):
    """对话轮次完成 - 本轮次所有交互完成时发布

    设计说明：
    - 包含本轮次的统计信息
    - total_messages 表示总共发布了多少个 message 事件
    """
    turn_id: str = Field(..., description="本轮次的唯一ID")
    agent_name: str = Field(..., description="Agent 名称")
    total_messages: int = Field(..., description="本轮次总消息数")
    total_usage: TokenUsage | None = Field(None, description="总 Token 使用统计")
    timestamp: str = Field(..., description="时间戳")
