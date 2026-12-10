"""Runtime control helpers for executor/tool boundary coordination."""

from __future__ import annotations

import base64
import json
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from intent_core.models.constants import (
    CURRENT_NODE_TYPE_KEY,
    EVALUATE_MODE_KEY,
    RUNTIME_CONTROL_CHANNEL_KEY,
    RUNTIME_CONTROL_EXECUTION_KEY,
    RUNTIME_CONTROL_NODE_ID_KEY,
    RUNTIME_CONTROL_NODE_NAME_KEY,
    RUNTIME_CONTROL_QUERY_PARAM,
    RUNTIME_CONTROL_SESSION_KEY,
    RUNTIME_CONTROL_STEP_KEY,
)
from intent_core.models.runtime_control import RuntimeControlScope
from intent_core.models.types import RuntimeMap


def build_control_key(
    *,
    channel: str | None,
    session_id: str | None,
) -> str | None:
    if not channel or not session_id:
        return None
    return f"{channel}:{session_id}"


def apply_runtime_control_metadata(
    metadata: dict[str, object],
    scope: RuntimeControlScope,
) -> None:
    """Write runtime control scope into a live metadata mapping."""
    metadata[RUNTIME_CONTROL_CHANNEL_KEY] = scope.channel
    metadata[RUNTIME_CONTROL_SESSION_KEY] = scope.session_id
    metadata[RUNTIME_CONTROL_EXECUTION_KEY] = scope.execution_id
    metadata[RUNTIME_CONTROL_NODE_ID_KEY] = scope.node_id
    metadata[RUNTIME_CONTROL_NODE_NAME_KEY] = scope.node_name
    if scope.node_type is not None:
        metadata[CURRENT_NODE_TYPE_KEY] = scope.node_type.value
    metadata[RUNTIME_CONTROL_STEP_KEY] = scope.step
    if scope.evaluate_mode:
        metadata[EVALUATE_MODE_KEY] = scope.evaluate_mode
    if scope.workspace_name:
        metadata["workspace_name"] = scope.workspace_name
    if scope.task_id:
        metadata["task_id"] = scope.task_id
    if scope.task_name:
        metadata["task_name"] = scope.task_name
    if scope.task_tools:
        metadata["task_tools"] = list(scope.task_tools)


def runtime_control_scope_from_metadata(
    metadata: RuntimeMap | None,
) -> RuntimeControlScope | None:
    """Parse a :class:`RuntimeControlScope` from a request metadata mapping.

    Callers pass either ``bridge.get_metadata()`` (always a :data:`RuntimeMap`)
    or ``None`` when no bridge is attached. Returns ``None`` when metadata is
    absent or carries no execution id.
    """
    if metadata is None:
        return None
    execution_id = str(metadata.get(RUNTIME_CONTROL_EXECUTION_KEY) or "").strip()
    if not execution_id:
        return None
    raw_task_tools = metadata.get("task_tools")
    task_tools = (
        [str(item) for item in raw_task_tools if isinstance(item, str) and item.strip()]
        if isinstance(raw_task_tools, list)
        else []
    )
    return RuntimeControlScope(
        channel=str(metadata.get(RUNTIME_CONTROL_CHANNEL_KEY) or ""),
        session_id=str(metadata.get(RUNTIME_CONTROL_SESSION_KEY) or ""),
        execution_id=execution_id,
        node_id=str(metadata.get(RUNTIME_CONTROL_NODE_ID_KEY) or ""),
        node_name=str(metadata.get(RUNTIME_CONTROL_NODE_NAME_KEY) or ""),
        node_type=metadata.get(CURRENT_NODE_TYPE_KEY) or None,
        step=int(metadata.get(RUNTIME_CONTROL_STEP_KEY) or 0),
        evaluate_mode=str(metadata.get(EVALUATE_MODE_KEY) or ""),
        workspace_name=str(metadata.get("workspace_name") or ""),
        task_id=str(metadata.get("task_id") or ""),
        task_name=str(metadata.get("task_name") or ""),
        task_tools=task_tools,
    )


def encode_runtime_control_scope(scope: RuntimeControlScope) -> str:
    """Serialize runtime control scope for transport in MCP URLs."""
    payload = json.dumps(scope.model_dump(mode="json"), separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_runtime_control_scope(token: str) -> RuntimeControlScope | None:
    """Deserialize runtime control scope from an MCP URL token."""
    value = token.strip()
    if not value:
        return None
    try:
        padded = value + "=" * (-len(value) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        return RuntimeControlScope.model_validate(payload)
    except Exception:
        return None


def bind_runtime_control_to_mcp_url(
    base_url: str,
    scope: RuntimeControlScope,
) -> str:
    """Attach runtime control scope to an MCP base URL."""
    if not base_url:
        return base_url
    split = urlsplit(base_url)
    query = parse_qs(split.query, keep_blank_values=True)
    query[RUNTIME_CONTROL_QUERY_PARAM] = [encode_runtime_control_scope(scope)]
    return urlunsplit((
        split.scheme,
        split.netloc,
        split.path,
        urlencode(query, doseq=True),
        split.fragment,
    ))


__all__ = [
    "apply_runtime_control_metadata",
    "bind_runtime_control_to_mcp_url",
    "build_control_key",
    "decode_runtime_control_scope",
    "encode_runtime_control_scope",
    "runtime_control_scope_from_metadata",
]
