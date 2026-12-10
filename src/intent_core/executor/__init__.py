"""
Lightweight executor interface.

Usage:
    from intent_core.executor import PydanticExecutor, ClaudeCodeExecutor

    executor = PydanticExecutor(model)
    result = await executor.run(prompt, schema=MySchema)
"""

from .base import Executor
from .pydantic import PydanticExecutor
from .messages import ToolCall, ToolResult, ConversationMessage

try:
    from .claude_code import ClaudeCodeExecutor
except ImportError:
    ClaudeCodeExecutor = None  # type: ignore[assignment,misc]

try:
    from .opencode import OpenCodeExecutor
except ImportError:
    OpenCodeExecutor = None  # type: ignore[assignment,misc]

try:
    from .codex import CodexExecutor
except ImportError:
    CodexExecutor = None  # type: ignore[assignment,misc]

from .discovery import DiscoveredExecutor, DiscoveryResult, discover_cli_executors

__all__ = [
    "Executor",
    "PydanticExecutor", "ClaudeCodeExecutor", "OpenCodeExecutor",
    "CodexExecutor",
    "DiscoveredExecutor", "DiscoveryResult", "discover_cli_executors",
    "ToolCall", "ToolResult", "ConversationMessage",
]
