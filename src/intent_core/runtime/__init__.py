"""APG Runtime - 核心执行引擎"""

from __future__ import annotations

from intent_core._lazy_imports import build_exports, resolve_export

_EXPORTS = build_exports(
    ("intent_core.runtime.executor", ("GraphRunner",)),
    ("intent_core.runtime.context", ("IntentContext",)),
    ("mtp.runtime", ("Instance",)),
    (
        "intent_core.runtime.aio",
        ("run_sync", "run_in_threadpool", "is_async_callable", "SyncAsyncBridgeError"),
    ),
    ("intent_core.runtime.oracle_function", ("OracleFunction",)),
    ("intent_core.tracing.tracer", ("Tracer", "Snapshot")),
    ("intent_core.runtime.channel", ("ThreadSafeChannel", "ChannelClosed", "ChannelFull")),
    (
        "intent_core.runtime.exceptions",
        (
            "RaiseException",
            "ErrorException",
            "PanicException",
            "ErrorCategory",
            "RaiseReason",
            "PanicReason",
        ),
    ),
)

__all__ = [
    "GraphRunner",
    "IntentContext",
    "Instance",
    "run_sync",
    "run_in_threadpool",
    "is_async_callable",
    "SyncAsyncBridgeError",
    "OracleFunction",
    "Tracer",
    "Snapshot",
    "ThreadSafeChannel",
    "ChannelClosed",
    "ChannelFull",
    "RaiseException",
    "ErrorException",
    "PanicException",
    "ErrorCategory",
    "RaiseReason",
    "PanicReason",
]


def __getattr__(name: str) -> object:
    return resolve_export(name, _EXPORTS, __name__)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
