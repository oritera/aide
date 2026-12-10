"""Hook lifecycle models — shared by intent_core and intent_claw.

HookEvent and MODIFYING_EVENTS live here so intent_core can dispatch by enum
without depending on intent_claw. MODIFYING_EVENTS is derived by convention.
"""

from __future__ import annotations

from enum import Enum
from typing import TypedDict

from pydantic import BaseModel, Field

from intent_core.models.types import RuntimeMap


class HookEvent(str, Enum):
    """Lifecycle events for hook dispatch. Modifying events run sequentially."""
    BEFORE_MESSAGE = "before_message"
    BEFORE_TURN = "before_turn"
    BEFORE_NODE = "before_node"
    BEFORE_MEMORY_SAVE = "before_memory_save"
    BEFORE_PATTERN = "before_pattern"
    BEFORE_TOOL_USE = "before_tool_use"
    BEFORE_MTP_TOOL_CALL = "before_mtp_tool_call"
    NODE_APPROVAL = "node_approval"
    BEFORE_CONNECTOR_JOB = "before_connector_job"
    AFTER_CONNECTOR_JOB = "after_connector_job"
    AFTER_MESSAGE = "after_message"
    AFTER_TURN = "after_turn"
    AFTER_NODE = "after_node"
    AFTER_PATTERN = "after_pattern"
    AFTER_TOOL_USE = "after_tool_use"
    AFTER_MTP_TOOL_CALL = "after_mtp_tool_call"
    ON_ERROR = "on_error"
    SESSION_END = "session_end"


def _is_modifying(event: HookEvent) -> bool:
    """Convention: before_* and node_approval are modifying (sequential, can block/modify)."""
    return event.value.startswith("before_") or event.value == "node_approval"


MODIFYING_EVENTS: frozenset[HookEvent] = frozenset(
    e for e in HookEvent if _is_modifying(e)
)

# ── Payload contract (Claude Code style: common envelope + event-specific keys) ──

HOOK_ENVELOPE_KEYS: tuple[str, ...] = (
    "hook_event_name",  # Injected by dispatcher; always present
    "session_id",       # Optional; set by caller when available
    "workspace",        # Optional
    "cwd",              # Optional
)

"""Event-specific payload keys (for docs and optional validation). Callers pass these; dispatcher adds hook_event_name."""
HOOK_EVENT_KEYS: dict[HookEvent, tuple[str, ...]] = {
    HookEvent.BEFORE_MESSAGE: ("content", "channel", "session_id"),
    HookEvent.AFTER_MESSAGE: ("content", "response", "session_id"),
    HookEvent.BEFORE_TURN: ("message", "session_len"),
    HookEvent.AFTER_TURN: ("message", "response"),
    HookEvent.BEFORE_NODE: ("node_id", "node_name", "node_type", "prompt"),
    HookEvent.AFTER_NODE: ("node_id", "node_name", "output", "error"),
    HookEvent.NODE_APPROVAL: ("node_id", "node_name", "output", "raw_response", "message"),
    HookEvent.BEFORE_PATTERN: ("name", "path", "user_input"),
    HookEvent.AFTER_PATTERN: ("name", "result"),
    HookEvent.BEFORE_CONNECTOR_JOB: ("connector", "workspace", "job_id", "events"),
    HookEvent.AFTER_CONNECTOR_JOB: ("connector", "workspace", "job_id", "status", "error"),
    HookEvent.BEFORE_TOOL_USE: ("code",),
    HookEvent.AFTER_TOOL_USE: ("code", "stdout", "error"),
    HookEvent.BEFORE_MTP_TOOL_CALL: (
        "call_id",
        "parent_call_id",
        "call_depth",
        "namespace",
        "toolset",
        "tool_name",
        "qualified_name",
        "infra_type",
        "args",
        "kwargs",
    ),
    HookEvent.AFTER_MTP_TOOL_CALL: (
        "call_id",
        "parent_call_id",
        "call_depth",
        "namespace",
        "toolset",
        "tool_name",
        "qualified_name",
        "infra_type",
        "args",
        "kwargs",
        "result",
        "error",
        "duration_ms",
    ),
    HookEvent.BEFORE_MEMORY_SAVE: (),
    HookEvent.ON_ERROR: (),
    HookEvent.SESSION_END: (),
}


# ── Typed payload contracts (formalized from HOOK_EVENT_KEYS above) ──


class BeforeMessagePayload(TypedDict):
    content: str
    channel: str
    session_id: str


class AfterMessagePayload(TypedDict):
    content: str
    response: str
    session_id: str


class BeforeTurnPayload(TypedDict):
    message: str
    session_len: int


class AfterTurnPayload(TypedDict):
    message: str
    response: str


class NodeHookPayload(TypedDict):
    node_id: str
    node_name: str
    node_type: str
    prompt: str


class NodeAfterPayload(TypedDict):
    node_id: str
    node_name: str
    output: str
    error: str


class NodeApprovalPayload(TypedDict):
    node_id: str
    node_name: str
    output: str
    raw_response: str
    message: str


class PatternHookPayload(TypedDict):
    name: str
    path: str
    user_input: str


class PatternAfterPayload(TypedDict):
    name: str
    result: str


class ConnectorJobPayload(TypedDict):
    connector: str
    workspace: str
    job_id: str


class ConnectorJobAfterPayload(ConnectorJobPayload):
    status: str
    error: str


class HookAction(str, Enum):
    CONTINUE = "continue"
    BLOCK = "block"
    MODIFY = "modify"


class HookResult(BaseModel):
    action: HookAction = HookAction.CONTINUE
    reason: str = ""
    data: RuntimeMap = Field(default_factory=dict)
    error: bool = False
