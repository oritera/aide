from __future__ import annotations

from intent_core.models.node import NodeType
from intent_core.models.runtime_control import RuntimeControlScope
from intent_core.runtime.control import (
    apply_runtime_control_metadata,
    bind_runtime_control_to_mcp_url,
    decode_runtime_control_scope,
    encode_runtime_control_scope,
    runtime_control_scope_from_metadata,
)


def _scope() -> RuntimeControlScope:
    return RuntimeControlScope(
        channel="task",
        session_id="resume-check",
        execution_id="exec-1",
        node_id="plan-node",
        node_name="Plan Node",
        node_type=NodeType.ACTION,
        step=2,
        evaluate_mode="hitl",
        workspace_name="ws",
        task_id="task-1",
        task_name="review",
        task_tools=["aide.checkpoint"],
    )


def test_runtime_control_metadata_round_trip() -> None:
    metadata: dict[str, object] = {}
    apply_runtime_control_metadata(metadata, _scope())

    restored = runtime_control_scope_from_metadata(metadata)

    assert restored == _scope()


def test_runtime_control_token_round_trip() -> None:
    token = encode_runtime_control_scope(_scope())

    assert decode_runtime_control_scope(token) == _scope()
    assert decode_runtime_control_scope("not-base64") is None


def test_runtime_control_mcp_url_binding() -> None:
    bound = bind_runtime_control_to_mcp_url("http://127.0.0.1:9000/mcp?transport=sse", _scope())

    assert "transport=sse" in bound
    assert "__aide_runtime_control=" in bound
