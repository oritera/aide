"""Runtime bridge — ContextVar-based injection from intent_claw into intent_core.

Replaces the former global mutable callbacks (_request_metadata_resolver,
_session_id_resolver) with a per-request ContextVar.  intent_claw sets the
bridge at request entry; intent_core reads it without reverse imports.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar, Token

from intent_core.models.types import RuntimeMap

__all__ = [
    "MetadataGetter",
    "RuntimeBridge",
    "SessionIdGetter",
    "get_bridge",
    "reset_bridge",
    "set_bridge",
]

SessionIdGetter = Callable[[], str]
MetadataGetter = Callable[[], RuntimeMap]


class RuntimeBridge:
    """Bridges intent_claw request scope into intent_core without reverse deps."""

    __slots__ = ("get_session_id", "get_metadata")

    def __init__(
        self,
        get_session_id: SessionIdGetter,
        get_metadata: MetadataGetter,
    ) -> None:
        self.get_session_id = get_session_id
        self.get_metadata = get_metadata


_current_bridge: ContextVar[RuntimeBridge | None] = ContextVar(
    "intent_runtime_bridge",
    default=None,
)


def set_bridge(bridge: RuntimeBridge) -> Token[RuntimeBridge | None]:
    """Activate a bridge for the current async context. Returns a reset token."""
    return _current_bridge.set(bridge)


def reset_bridge(token: Token[RuntimeBridge | None]) -> None:
    """Restore the previous bridge (or None) using the token from set_bridge."""
    _current_bridge.reset(token)


def get_bridge() -> RuntimeBridge | None:
    """Return the active bridge, or None if outside a request scope."""
    return _current_bridge.get()
