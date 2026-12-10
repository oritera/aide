"""Runtime instance types re-exported for intent_core consumers."""

from mtp.runtime.runtime import (
    ExecHook,
    ExecHookPayload,
    ExecHookResult,
    Instance,
)

RuntimeInstance = Instance

__all__ = [
    "ExecHook",
    "ExecHookPayload",
    "ExecHookResult",
    "Instance",
    "RuntimeInstance",
]
