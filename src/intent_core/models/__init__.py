"""
APG数据模型模块

定义APG的核心数据结构:
- Node: 节点模型
- Edge: 边模型
- SubGraph: 子图模型
- Recorder: 事件记录与解析
- AgentResponse: Agent响应模型
- Event Types: 所有事件类型定义
"""

from intent_core.models.node import Node, NodeType
from intent_core.models.edge import Edge
from intent_core.models.graph import SubGraph
from intent_core.models.agent import AgentResponse, BlockingRecord
from intent_core.models.prompt import Prompt
from intent_core.models.intent import IntentInput
from intent_core.models.hooks import (
    HOOK_ENVELOPE_KEYS,
    HOOK_EVENT_KEYS,
    HookAction,
    HookEvent,
    HookResult,
    MODIFYING_EVENTS,
)
from intent_core.models.event import (
    # Event Type Enum
    EventType,
    RaiseReason,
    ErrorCategory,
    PanicReason,
    MessageKind,
    # Event Base Classes
    BaseEvent,
    RuntimeEvent,
    AgentEvent,
    # Execution Events
    ExecutionStartEvent,
    ExecutionCompleteEvent,
    ExecutionResultEvent,
    # Node Events
    NodeStartEvent,
    NodeInputEvent,
    NodeOutputEvent,
    # Agent Events - Message/Part Events
    MessagePart,
    PartEvent,
    ModelRequestEvent,
    ModelResponseEvent,
    SystemPromptPartEvent,
    UserPromptPartEvent,
    TextPartEvent,
    ThinkingPartEvent,
    ToolCallPartEvent,
    ToolReturnPartEvent,
    # Agent Events - Turn Events
    ConversationTurnStartEvent,
    MessageStartEvent,
    ModelResponseCompleteEvent,
    ConversationTurnCompleteEvent,
    # IntentNode Events (起始节点)
    IntentNodeStartEvent,
    IntentNodeResultEvent,
    # Error Events
    ErrorEvent,
    RaiseEvent,
    PanicEvent,
    # Control Events
    UserAbortEvent,
    SkipNodeEvent,
    PauseProgressEvent,
    ResumeProgressEvent,
    # Intent-lang Observability Events
    IntentEvent,
    IntentKind,
    IntentPhase,
    FactEvent,
    GoalEvent,
    MtpToolCallStartEvent,
    MtpToolCallCompleteEvent,
    ExecutionGraphEvent,
    # Input Events (Reverse Channel)
    InputEvent,
    UserInputEvent,
    ParamInputEvent,
    AbortInputEvent,
    SkipInputEvent,
    # Claw Events
    OutboundKind,
    ClawInboundEvent,
    ClawOutboundEvent,
    # Session lifecycle
    SessionMetadataEvent,
)

__all__ = [
    # Hook lifecycle (core)
    "HOOK_ENVELOPE_KEYS",
    "HOOK_EVENT_KEYS",
    "HookAction",
    "HookEvent",
    "HookResult",
    "MODIFYING_EVENTS",
    # Core Models
    "Node",
    "NodeType",
    "Edge",
    "SubGraph",
    "Recorder",
    "EventRecord",
    "ParseError",
    "AgentResponse",
    "BlockingRecord",
    "Prompt",
    "IntentInput",
    # Event Type Enum
    "EventType",
    "RaiseReason",
    "ErrorCategory",
    "PanicReason",
    "MessageKind",
    # Event Base Classes
    "BaseEvent",
    "RuntimeEvent",
    "AgentEvent",
    # Execution Events
    "ExecutionStartEvent",
    "ExecutionCompleteEvent",
    "ExecutionResultEvent",
    # Node Events
    "NodeStartEvent",
    "NodeInputEvent",
    "NodeOutputEvent",
    # Agent Events - Part Events
    "MessagePart",
    "PartEvent",
    "ModelRequestEvent",
    "ModelResponseEvent",
    "SystemPromptPartEvent",
    "UserPromptPartEvent",
    "TextPartEvent",
    "ThinkingPartEvent",
    "ToolCallPartEvent",
    "ToolReturnPartEvent",
    # Agent Events - Turn Events
    "ConversationTurnStartEvent",
    "MessageStartEvent",
    "ModelResponseCompleteEvent",
    "ConversationTurnCompleteEvent",
    # IntentNode Events (起始节点)
    "IntentNodeStartEvent",
    "IntentNodeResultEvent",
    # Error Events
    "ErrorEvent",
    "RaiseEvent",
    "PanicEvent",
    # Control Events
    "UserAbortEvent",
    "SkipNodeEvent",
    "PauseProgressEvent",
    "ResumeProgressEvent",
    # Intent-lang Observability Events
    "IntentEvent",
    "IntentKind",
    "IntentPhase",
    "FactEvent",
    "GoalEvent",
    "MtpToolCallStartEvent",
    "MtpToolCallCompleteEvent",
    "ExecutionGraphEvent",
    # Input Events (Reverse Channel)
    "InputEvent",
    "UserInputEvent",
    "ParamInputEvent",
    "AbortInputEvent",
    "SkipInputEvent",
    # Claw Events
    "OutboundKind",
    "ClawInboundEvent",
    "ClawOutboundEvent",
    "SessionMetadataEvent",
]


def __getattr__(name: str):
    if name in {"Recorder", "EventRecord", "ParseError"}:
        from intent_core.tracing.record import EventRecord, ParseError, Recorder

        return {
            "Recorder": Recorder,
            "EventRecord": EventRecord,
            "ParseError": ParseError,
        }[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

