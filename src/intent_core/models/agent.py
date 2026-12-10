"""
Agent 相关模型定义
"""

from __future__ import annotations

import json as _json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from intent_core.models.types import RuntimeMap, UsageMetrics


class BlockingRecord(BaseModel):
    """Successful python_exec execution record."""

    tool_call_id: str = Field(..., description="Tool call ID")
    turn_id: str | None = Field(default=None, description="Conversation turn ID")
    code: str = Field(..., description="Executed code")
    output: object = Field(..., description="Tool output")


class TitleSummary(BaseModel):
    """Structured handoff summary produced by the reasoning oracle.

    Populated by an independent lightweight LLM pass over the main action's
    free-text output; not set by the main turn itself.
    """

    model_config = ConfigDict(extra="ignore")

    title: str = Field(
        default="",
        description="Single-line title (keep under ~120 chars per prompt guidance).",
    )
    summary: str = Field(
        default="",
        description="Concise summary (keep under ~200 chars per prompt guidance).",
    )


class AgentResponse(BaseModel):
    """Unified result type for all agent/executor output."""

    status: Literal["completed", "suspended"] = Field(
        default="completed",
        description="Runtime completion state. Suspended means waiting for external resume input.",
    )

    # === Content fields ===
    title: str | None = Field(
        default=None, description="Short title for this node output"
    )
    summary: str | None = Field(
        default=None, description="One-line summary of what was done"
    )
    message: str | None = Field(default=None, description="Natural-language output")
    # ``data`` is intentionally ``object`` — raw structured output from any LLM
    # backend (Claude, GPT, Codex, …). Each node/task decides its own shape;
    # consumers validate at the use-site.
    data: object | None = Field(
        default=None, description="Structured data payload (polymorphic)"
    )
    error: str | None = Field(None, description="错误信息")
    # === Metadata fields ===
    raw_response: str = Field(default="", description="Raw LLM text")
    usage: UsageMetrics = Field(default_factory=dict, description="Token usage")
    heap: RuntimeMap | None = Field(default=None, description="执行上下文堆数据")
    blockings: list[BlockingRecord] = Field(
        default_factory=list,
        description="python_exec 执行记录",
    )
    execution_path: list[str] = Field(
        default_factory=list,
        description="执行路径（仅用于最终结果）",
    )

    def to_markdown(self, *, max_len: int = 3000) -> str:
        """Render output as human-readable markdown.

        Priority: message (natural language) > error > JSON-formatted data.
        """
        if self.message:
            return self.message[:max_len]
        if self.error:
            return self.error[:max_len]
        if self.data is not None:
            try:
                return _json.dumps(self.data, indent=2, ensure_ascii=False)[:max_len]
            except (TypeError, ValueError):
                return str(self.data)[:max_len]
        return self.raw_response[:max_len] if self.raw_response else "(no output)"
