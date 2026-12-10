"""
Aide Pattern Interpreter

A framework for executing AI-driven workflows
based on expert knowledge encoded as executable graphs.
"""

from __future__ import annotations

from intent_core._lazy_imports import build_exports, resolve_export

__version__ = "0.1.0"

_EXPORTS = build_exports(
    (
        "intent_core.parser.apg_parser",
        ("PatternParser",),
    ),
    (
        "intent_core.runtime.executor",
        ("GraphRunner",),
    ),
    (
        "intent_core.runtime.event",
        ("EventBus", "EventStream"),
    ),
    (
        "intent_config",
        ("config_manager", "ConfigManager", "AideConfig", "ProviderConfig"),
    ),
    (
        "intent_core.models.graph",
        ("SubGraph",),
    ),
    (
        "intent_core.models.node",
        ("Node", "NodeType"),
    ),
    (
        "intent_core.models.edge",
        ("Edge",),
    ),
    (
        "intent_core.models.intent",
        ("IntentInput",),
    ),
    (
        "intent_core.models.agent",
        ("AgentResponse",),
    ),
    (
        "intent_core.tracing.record",
        ("Recorder", "EventRecord"),
    ),
    (
        "intent_core.executor",
        ("Executor", "PydanticExecutor", "ClaudeCodeExecutor", "ToolCall", "ToolResult", "ConversationMessage"),
    ),
    (
        "intent_core.runtime.context",
        ("IntentContext",),
    ),
    (
        "intent_core.runtime.oracle_function",
        ("OracleFunction",),
    ),
    (
        "intent_core.tracing.tracer",
        ("Tracer", "Snapshot"),
    ),
    (
        "intent_core.runtime.compiler",
        ("create_node_compiler",),
    ),
    (
        "intent_core.runtime.state",
        ("SupervisorState", "SupervisorDeps"),
    ),
    (
        "intent_core.executor.adapter",
        ("EventContext", "StreamState"),
    ),
    (
        "intent_core.prompting",
        (
            "BuiltSection",
            "MarkdownPromptRenderer",
            "PromptCompileContext",
            "PromptCompiler",
            "PromptRenderer",
            "PromptSection",
            "XmlPromptRenderer",
        ),
    ),
    (
        "intent_core.runtime.exceptions",
        (
            "EventException",
            "RaiseException",
            "ErrorException",
            "PanicException",
            "ErrorCategory",
            "RaiseReason",
            "PanicReason",
        ),
    ),
    (
        "intent_core.parser.validator",
        ("GraphValidator",),
    ),
)

__all__ = [
    # Primary
    "PatternParser",
    "GraphRunner",
    "EventBus",
    "EventStream",
    "config_manager",
    # Models
    "SubGraph",
    "Node",
    "NodeType",
    "Edge",
    "IntentInput",
    "AgentResponse",
    "Recorder",
    "EventRecord",
    # Executors
    "Executor",
    "PydanticExecutor",
    "ClaudeCodeExecutor",
    "ToolCall",
    "ToolResult",
    "ConversationMessage",
    # Runtime
    "IntentContext",
    "OracleFunction",
    "Tracer",
    "Snapshot",
    "create_node_compiler",
    "BuiltSection",
    "MarkdownPromptRenderer",
    "PromptCompiler",
    "PromptCompileContext",
    "PromptRenderer",
    "PromptSection",
    "XmlPromptRenderer",
    "SupervisorState",
    "SupervisorDeps",
    "EventContext",
    "StreamState",
    # Config
    "ConfigManager",
    "AideConfig",
    "ProviderConfig",
    # Exceptions
    "EventException",
    "RaiseException",
    "ErrorException",
    "PanicException",
    "ErrorCategory",
    "RaiseReason",
    "PanicReason",
    # Parser
    "GraphValidator",
]


def __getattr__(name: str) -> object:
    return resolve_export(name, _EXPORTS, __name__)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
