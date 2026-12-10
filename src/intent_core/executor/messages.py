"""
Executor 消息类型 - 标准消息格式

保持简洁：只定义必需的消息类型
"""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, Field

from intent_core.models.types import RuntimeMap, TokenUsage, ToolArguments


class ToolCall(BaseModel):
    """工具调用消息"""
    tool_name: str = Field(..., description="工具名称")
    args: ToolArguments = Field(default_factory=dict, description="工具参数")


class ToolResult(BaseModel):
    """工具执行结果消息.

    ``result`` is intentionally ``object`` — tools return any JSON-serializable
    value, and the concrete shape is tool-specific. Consumers validate at
    the use-site.
    """
    tool_name: str = Field(..., description="工具名称")
    result: object = Field(..., description="工具执行结果（polymorphic）")


class ConversationMessage(BaseModel):
    """对话消息（用于 verbose 模式）"""
    message_type: str = Field(..., description="消息类型")
    parts: list[RuntimeMap] = Field(default_factory=list)
    usage: TokenUsage | None = Field(None)


ToolCallCallback = Callable[[ToolCall], None]
ToolResultCallback = Callable[[ToolResult], None]
ConversationCallback = Callable[[ConversationMessage], None]
