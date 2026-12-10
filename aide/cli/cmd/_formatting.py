"""Formatting and masking utilities for CLI display."""

import json
from typing import Any


def mask_api_key(key: str) -> str:
    """隐藏 API Key 的大部分内容。"""
    if not key or len(key) < 10:
        return "***"
    return f"{key[:8]}...{key[-4:]}"


def fmt_tokens(n: int) -> str:
    """Format token count for display (e.g. 1.2M, 45.3K, 1,234)."""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}K"
    if n >= 1_000:
        return f"{n:,}"
    return str(n)


def extract_total_tokens(data_json: str) -> int:
    """Extract total_tokens from a serialized ConversationTurnCompleteEvent."""
    try:
        payload: dict[str, Any] = json.loads(data_json)
    except (json.JSONDecodeError, TypeError):
        return 0
    usage: dict[str, int] | None = payload.get("total_usage")
    if usage is None:
        return 0
    return int(usage.get("total_tokens", 0))
