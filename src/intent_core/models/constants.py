"""Centralized constants — single source of truth for intent_core runtime."""

from __future__ import annotations

# Mailbox keys
PENDING_INPUTS_KEY = "pending_inputs"

# Runtime control metadata/query keys
RUNTIME_CONTROL_QUERY_PARAM = "__aide_runtime_control"
RUNTIME_CONTROL_CHANNEL_KEY = "_runtime_control_channel"
RUNTIME_CONTROL_SESSION_KEY = "_runtime_control_session_id"
RUNTIME_CONTROL_EXECUTION_KEY = "_runtime_control_execution_id"
RUNTIME_CONTROL_NODE_ID_KEY = "_runtime_control_node_id"
RUNTIME_CONTROL_NODE_NAME_KEY = "_runtime_control_node_name"
RUNTIME_CONTROL_STEP_KEY = "_runtime_control_step"
CURRENT_NODE_TYPE_KEY = "_current_node_type"
CURRENT_STEP_KEY = "_current_step"
EVALUATE_MODE_KEY = "_evaluate_mode"
